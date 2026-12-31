#include "StatisticsWriter.h"
#include <unordered_map>
#include <bit>
#include "MosaixTimeframeInfo.h"
#include "TrackMonitoring.h"
#include "HotChannels.h"
#include "MonitoringMask.h"
#include "../splitting/MosaixClusterLinks.h"
#include "../splitting/MosaixTimeframeSelection.h"
#include "../splitting/MosaixPixelMask.h"
#include "../alignment/AlignmentContextFactory.h"

#include <JANA/JApplication.h>
#include <JANA/JEventProcessor.h>
#include <JANA/Topology/JEventMapArrow.h>
#include <JANA/Topology/JFoldArrow.h>
#include <JANA/Topology/JTopologyBuilder.h>
#include <JANA/Topology/JUnfoldArrow.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4eic/TrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <TFile.h>
#include <TH1D.h>
#include <TH2D.h>
#include <TROOT.h>
#include <TObjString.h>

#include <algorithm>
#include <array>
#include <boost/multiprecision/cpp_int.hpp>
#include <cmath>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <syncstream>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {
using Info = eic::telescope::streaming::MosaixTimeframeInfo;
using Time = boost::multiprecision::cpp_rational;
// Keep the existing reference and adjacent names for archived viewers. Extra
// unordered pairs allow changing the spatial reference without another replay.
struct CorrelationPair {
  unsigned left, right;
  std::string suffix;
  bool timing; // Signed ΔWindow uses the acquisition reference only.
};
std::vector<CorrelationPair> correlationPairs(unsigned reference, unsigned layers) {
  std::vector<CorrelationPair> result;
  for (unsigned i = 0; i < layers; ++i)
    if (i != reference)
      result.push_back({reference, i, "_ref" + std::to_string(reference) + "_l" + std::to_string(i), true});
  for (unsigned i = 0; i + 1 < layers; ++i)
    result.push_back({i, i + 1, "_adj" + std::to_string(i) + "_l" + std::to_string(i + 1), false});
  for (unsigned i = 0; i < layers; ++i)
    for (unsigned j = i + 2; j < layers; ++j)
      if (i != reference && j != reference)
        result.push_back({i, j, "_pair" + std::to_string(i) + "_l" + std::to_string(j), false});
  return result;
}

struct Configuration {
  std::string output = "monitoring.root";
  std::string auditPath, acquisitionLog;
  unsigned windowsPerTF = 0;
  int maxRawHitsPerTF = 0;
  mosaix::monitoring::SnapshotConfig snapshots;
  unsigned reference = 0;
  int xBins = 240, yBins = 240;
  double xMin = -30., xMax = 30., yMin = -30., yMax = 30.;
};

struct Interval { Time start, end; };

Time rational(const Info::Tick& tick) {
  return Time(tick.numerator) / tick.denominator;
}

std::optional<Interval> window(const Info& tf, const Info::Hit& hit) {
  if (tf.timeBasis == Info::TimeBasis::BoardTicks) {
    // Both endpoints are in a common board clock within a TF.
    if (!tf.boardHz || !hit.closed || !hit.end ||
        !hit.start.denominator || !hit.end->denominator)
      return {};
    Interval result{rational(hit.start), rational(*hit.end)};
    if (result.start >= result.end) return {};
    return result;
  }
  if (!hit.nominal || !hit.nominal->startSeconds.denominator ||
      !hit.nominal->durationSeconds.denominator || !hit.nominal->durationSeconds.numerator)
    return {};
  const auto start = rational(hit.nominal->startSeconds);
  return Interval{start, start + rational(hit.nominal->durationSeconds)};
}

struct Hit {
  double x, y;
  std::optional<Interval> time;
  std::optional<std::uint64_t> relative;
  double windowSeconds;
  std::size_t recIndex, rawIndex;
  bool hidden = false;
};

template <class Hist, class... Args>
auto histogram(Args&&... args) {
  // Initialize under a null ROOT directory without changing global AddDirectory state.
  TDirectory::TContext context(nullptr);
  auto value = std::make_unique<Hist>(std::forward<Args>(args)...);
  value->SetDirectory(nullptr);
  return value;
}

struct SpatialMap {
  std::unique_ptr<TH2D> hist;
  mosaix::monitoring::MapChanges changes;
  void fill(double x, double y, bool record) {
    int bin = hist->Fill(x, y);
    if (!record) return;
    // ROOT returns -1 for a flow bin excluded from its statistical moments,
    // even though it incremented that bin.
    if (bin < 0) bin = hist->FindFixBin(x, y);
    changes.mark(hist->GetNcells(), bin);
  }
};

class MosaixMonitoring final : public JEventProcessor {
public:
  MosaixMonitoring(Configuration config, std::shared_ptr<mosaix::monitoring::MonitoringState> state)
      : cfg(std::move(config)), layers(cfg.snapshots.layerCount), pairs(correlationPairs(cfg.reference, layers)),
        windowsByLayer(pairs.size()), data(std::move(state)), rawHitsByLayer(layers), maps(layers),
        xx(pairs.size()), yy(pairs.size()) {
    SetLevel(JEventLevel::Timeslice);
    SetTypeName("MosaixMonitoring");
    if (cfg.reference >= layers || cfg.output.empty() || cfg.xBins < 1 || cfg.yBins < 1 ||
        !std::isfinite(cfg.xMin) || !std::isfinite(cfg.xMax) || cfg.xMin >= cfg.xMax ||
        !std::isfinite(cfg.yMin) || !std::isfinite(cfg.yMax) || cfg.yMin >= cfg.yMax)
      throw std::invalid_argument("Invalid MosaixMonitoring axis, output or reference layer");
    if (cfg.windowsPerTF && !cfg.acquisitionLog.empty())
      throw std::invalid_argument("Choose acquisitionLog or windowsPerTF");
    recordChanges = cfg.snapshots.enabled && cfg.snapshots.fullEvery > 1;
    ROOT::EnableThreadSafety();
    quality = histogram<TH1D>("timeframes", "Parent Timeslices", 6, 0., 6.);
    const char* labels[] = {"total", "empty", "incomplete", "completeness_unknown", "accepted", "rejected"};
    for (int index = 0; index < 6; ++index) quality->GetXaxis()->SetBinLabel(index + 1, labels[index]);
    rawHitsPerTF = histogram<TH1D>("raw_hits_per_tf", "All parent Timeslices;Raw hits per TF;Timeframes",
                                    128, -0.5, 127.5);
    rawHitsPerTF->SetCanExtend(TH1::kXaxis);
    // Positive x-axis for logarithmic display. Zero hits go to the underflow bin.
    // Individual integer bins through 128, then progressively wider bins.
    // Fixed edges keep layer plots and successive snapshots comparable.
    std::vector<double> rawEdges;
    for (unsigned n = 0; n <= 128; ++n) rawEdges.push_back(n + .5);
    for (double edge = 256.5; edge <= std::ldexp(1., 65); edge *= 2.)
      rawEdges.push_back(edge);
    for (unsigned layer = 0; layer < layers; ++layer) {
      const auto name = "raw_hits_per_tf_l" + std::to_string(layer);
      rawHitsByLayer[layer] = histogram<TH1D>(name.c_str(),
          "All parent Timeslices;Raw hits per TF (positive);Timeframes per bin",
          static_cast<int>(rawEdges.size() - 1), rawEdges.data());
    }
    maskCounts = histogram<TH2D>("pixel_mask_counts", "Raw hits in accepted TFs;Layer;Pixel mask",
                                 layers + 1, 0., layers + 1., 3, 0., 3.);
    maskCounts->GetXaxis()->SetBinLabel(1, "All");
    for (unsigned layer = 0; layer < layers; ++layer)
      maskCounts->GetXaxis()->SetBinLabel(layer + 2, ("L" + std::to_string(layer)).c_str());
    maskCounts->GetYaxis()->SetBinLabel(1, "Before");
    maskCounts->GetYaxis()->SetBinLabel(2, "Masked");
    maskCounts->GetYaxis()->SetBinLabel(3, "After");
    layerQuality = histogram<TH2D>("layer_quality", "Readout counts;Layer;Category", layers, 0., layers, 5, 0., 5.);
    const char* categories[] = {"no_raw_hits", "coverage_issue", "late_hit", "incomplete_window_hit", "unknown_time_hit"};
    for (int index = 0; index < 5; ++index)
      layerQuality->GetYaxis()->SetBinLabel(index + 1, categories[index]);

    for (unsigned layer = 0; layer < layers; ++layer) {
      const std::string id = std::to_string(layer);
      maps[layer].hist = histogram<TH2D>(("hit_xy_l" + id).c_str(), ("Layer " + id +
          ";Monitoring X [mm];Monitoring Y [mm]").c_str(),
          cfg.xBins, cfg.xMin, cfg.xMax, cfg.yBins, cfg.yMin, cfg.yMax);
    }
    for (unsigned layer = 0; layer < pairs.size(); ++layer) {
      const auto& suffix = pairs[layer].suffix;
      xx[layer].hist = histogram<TH2D>(("corr_x" + suffix).c_str(),
          "Overlapping windows;Reference X [mm];Layer X [mm]",
          cfg.xBins, cfg.xMin, cfg.xMax, cfg.xBins, cfg.xMin, cfg.xMax);
      yy[layer].hist = histogram<TH2D>(("corr_y" + suffix).c_str(),
          "Overlapping windows;Reference Y [mm];Layer Y [mm]",
          cfg.yBins, cfg.yMin, cfg.yMax, cfg.yBins, cfg.yMin, cfg.yMax);
    }
  }

  void Init() override {
    statistics = mosaix::monitoring::RunStatistics::get(GetApplication());
    auto* params = GetApplication()->GetJParameterManager();
    if (params->Exists("telescope_zmq_source:run_id"))
      cfg.snapshots.runId = params->GetParameterValue<std::string>("telescope_zmq_source:run_id");
    if (params->Exists("MosaixTimeframeSelection:max_raw_hits_per_tf"))
      cfg.maxRawHitsPerTF = params->GetParameterValue<int>("MosaixTimeframeSelection:max_raw_hits_per_tf");
    if (statistics)
      sampler = mosaix::monitoring::startStatistics(GetApplication(), cfg.snapshots, data, statistics);
    if (!cfg.snapshots.enabled) return;
    writer = mosaix::monitoring::startWriter(cfg.snapshots, cfg.reference,
        [this](std::uint64_t previous) { return capture(previous); });
  }

  void Process(const std::shared_ptr<const JEvent>& event) override {
    if (event->GetLevel() != JEventLevel::Timeslice)
      throw std::runtime_error("MOSAIX monitoring expected a parent Timeslice");
    const auto& header = event->GetCollection<edm4hep::EventHeader>("EventHeader")->at(0);
    const auto* tf = event->GetSingle<Info>();
    const auto* raw = event->GetCollection<edm4eic::RawTrackerHit>("MosaixRawHits");
    namespace splitting = eicrecon::telescope::splitting;
    const auto* selection = event->GetSingleStrict<splitting::MosaixTimeframeSelection>(splitting::selectionTag);
    const auto assignments = event->Get<telescope::GeometryAlignmentService::Assignment>(
        telescope::kMosaixAlignmentAssignment, false);
    if (assignments.size() > 1 || (!assignments.empty() && !assignments.front()->snapshot))
      throw std::runtime_error("Invalid MOSAIX alignment assignment");
    const std::optional<std::uint64_t> version = assignments.empty() ? std::nullopt :
        std::optional<std::uint64_t>{assignments.front()->snapshot->version};
    if (tf->index != event->GetEventNumber() || tf->index != header.getEventNumber() ||
        event->GetRunNumber() != header.getRunNumber() || tf->hits.size() != raw->size() ||
        selection->nRawHits != raw->size())
      throw std::runtime_error("MOSAIX parent identity or raw-hit metadata mismatch");

    std::array<std::vector<Hit>, mosaix_layers::maxCount> hits;
    std::array<std::array<unsigned, 5>, mosaix_layers::maxCount> counts{};
    std::array<std::size_t, mosaix_layers::maxCount> before{}, removed{};
    const unsigned mask = tf->activeLayerMask;
    if (mask >> layers)
      throw std::runtime_error("MOSAIX readout mask exceeds physical layer count");
    if (!(mask & (1u << cfg.reference)))
      throw std::runtime_error("MOSAIX monitoring reference layer is inactive");
    for (unsigned layer = 0; layer < layers; ++layer)
      counts[layer][0] = (mask >> layer) & 1u;
    std::vector<std::optional<Interval>> windows;
    if (selection->accepted) windows.reserve(raw->size());
    std::unordered_map<std::uint64_t, unsigned> occupied;
    bool nominal = tf->timeBasis != Info::TimeBasis::BoardTicks;
    for (const auto& meta : tf->hits) {
      if (meta.layer >= layers || !(mask & (1u << meta.layer)))
        throw std::runtime_error("MOSAIX monitoring hit outside the readout mask");
      auto& count = counts[meta.layer];
      ++before[meta.layer];
      if (statistics && nominal) {
        if (meta.nominal) occupied[meta.nominal->relativeWindow] |= 1u << meta.layer;
        else nominal = false;
      }
      count[0] = 0;
      count[2] += meta.late;
      const bool incomplete = tf->timeBasis == Info::TimeBasis::BoardTicks &&
                              (!meta.closed || !meta.end);
      count[3] += incomplete;
      auto interval = window(*tf, meta);
      count[4] += !interval;
      if (selection->accepted) windows.push_back(meta.late ? std::nullopt : std::move(interval));
    }
    for (unsigned layer = 0; layer < layers; ++layer) {
      if (!(mask & (1u << layer))) continue;
      const auto source = "layer" + std::to_string(layer);
      counts[layer][1] = !tf->layerIssues[layer].empty() ||
          std::ranges::find(tf->missingWatermarks, source) != tf->missingWatermarks.end() ||
          std::ranges::find(tf->unresolvedLayers, source) != tf->unresolvedLayers.end();
    }
    const splitting::MosaixClusterLinks* clusters = nullptr;
    const splitting::MosaixMaskedHits* excluded = nullptr;
    if (selection->accepted) {
      const auto* rec = event->GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
      const auto masked = event->Get<splitting::MosaixMaskedHits>(splitting::maskedTag);
      if (masked.size() > 1) throw std::runtime_error("Multiple MOSAIX pixel mask results");
      if (!masked.empty()) {
        excluded = masked.front();
        for (auto index : excluded->indices) ++removed.at(tf->hits.at(index).layer);
      }
      const auto links = event->Get<splitting::MosaixClusterLinks>(splitting::clusterTag);
      if (links.size() > 1 || (!links.empty() && links.front()->members.size() != rec->size()))
        throw std::runtime_error("Inconsistent MOSAIX cluster links");
      if (!links.empty()) clusters = links.front();
      std::size_t recIndex = 0;
      for (const auto hit : *rec) {
        const auto linked = hit.getRawHit();
        if (!linked.isAvailable()) throw std::runtime_error("MOSAIX RecHit has no RawHit relation");
        const auto id = linked.getObjectID();
        if (id.index < 0 || static_cast<std::size_t>(id.index) >= raw->size() ||
            raw->at(id.index).getObjectID() != id || raw->at(id.index).getCellID() != hit.getCellID())
          throw std::runtime_error("MOSAIX RecHit has an inconsistent RawHit relation in run " +
              std::to_string(header.getRunNumber()) + " TF " + std::to_string(tf->index) +
              " alignment " + (version ? std::to_string(*version) : "unassigned"));
        const auto point = hit.getPosition();
        if (!std::isfinite(point.y) || !std::isfinite(point.z))
          throw std::runtime_error("MOSAIX RecHit has a non-finite transverse position");
        const auto& meta = tf->hits[id.index];
        hits[meta.layer].push_back({point.y, point.z, windows[id.index],
            meta.nominal ? std::optional{meta.nominal->relativeWindow} : std::nullopt,
            meta.nominal && meta.nominal->durationSeconds.denominator ?
                double(meta.nominal->durationSeconds.numerator) / meta.nominal->durationSeconds.denominator : 0.,
            recIndex++, static_cast<std::size_t>(id.index)});
      }
    }

    std::lock_guard lock(data->mutex);
    data->checkMask(mask);
    const auto offset = acquisitionOffset(*tf, header.getRunNumber());
    data->finishParent(header.getRunNumber(), tf->index);
    auto& totals = data->totals;
    if (!cfg.auditPath.empty()) {
      std::ofstream audit;
      audit.exceptions(std::ios::failbit | std::ios::badbit);
      audit.open(cfg.auditPath, std::ios::app);
      audit << header.getRunNumber() << ' ' << tf->index << ' '
            << (version ? std::to_string(*version) : "unassigned") << std::endl;
    }
    if (cfg.snapshots.enabled) {
      ++totals.revision;
      ++totals.timeframes;
      ++totals.versions[version ? std::to_string(*version) : "unassigned"];
      if (!totals.runs.contains(header.getRunNumber())) requireCheckpoint = true;
      ++totals.runs[header.getRunNumber()];
    }
    quality->Fill(0.5);
    quality->Fill(selection->accepted ? 4.5 : 5.5);
    rawHitsPerTF->Fill(selection->nRawHits);
    for (unsigned layer = 0; layer < layers; ++layer)
      if (mask & (1u << layer)) rawHitsByLayer[layer]->Fill(before[layer]);
    if (!selection->accepted)
      logRejected(*tf, *selection, header.getRunNumber(), before, offset);
    if (selection->accepted) {
      hotChannels.beginFrame();
      // The reconstruction factory emits masked indices in parent input order.
      std::size_t next = 0;
      for (std::size_t i = 0; i < raw->size(); ++i) {
        const bool masked = excluded && next < excluded->indices.size() && excluded->indices[next] == i;
        hotChannels.hit(raw->at(i).getCellID(), masked);
        if (masked) ++next;
      }
      // Count individual readout hits, never clusters or rejected bursts.
      for (unsigned layer = 0; layer < layers; ++layer) {
        if (!before[layer]) continue;
        for (double x : {0.5, layer + 1.5}) {
          maskCounts->Fill(x, 0.5, before[layer]);
          maskCounts->Fill(x, 1.5, removed[layer]);
          maskCounts->Fill(x, 2.5, before[layer] - removed[layer]);
        }
      }
    }
    if (raw->empty()) quality->Fill(1.5);
    const bool coverageIssue = !tf->boardIssues.empty() || std::ranges::any_of(
        counts, [](const auto& layer) { return layer[1] != 0; });
    if (tf->timeBasis == Info::TimeBasis::BoardTicks) {
      if (!tf->complete) quality->Fill(2.5);
    } else if (coverageIssue) quality->Fill(2.5);
    else quality->Fill(3.5);
    for (unsigned layer = 0; layer < layers; ++layer) {
      for (unsigned category = 0; category < counts[layer].size(); ++category)
        if (counts[layer][category])
          layerQuality->Fill(layer + .5, category + .5, counts[layer][category]);
      for (auto& hit : hits[layer]) {
        if (!displayMask.empty()) {
          auto hidden = [&](std::size_t i) { return displayMask.contains(raw->at(i).getCellID()); };
          hit.hidden = clusters ? std::ranges::any_of(clusters->members.at(hit.recIndex), hidden)
                                : hidden(hit.rawIndex);
        }
        if (!hit.hidden) maps[layer].fill(hit.x, hit.y, recordChanges);
      }
    }
    // Pair hits directly within this TF, with identical timing cuts for both views.
    for (unsigned layer = 0; layer < pairs.size(); ++layer) {
      const unsigned left = pairs[layer].left, right = pairs[layer].right;
      correlate(layer, hits[left], hits[right]);
      if (tf->timeBasis != Info::TimeBasis::BoardTicks)
        correlateWindows(layer, hits[left], hits[right], offset);
    }
    if (statistics) statistics->change(header.getRunNumber(), [&](auto& run) {
      ++run.processed;
      run.mask = mask;
      run.windows &= nominal;
      run.beam += occupied.size();
      for (auto [index, bits] : occupied) {
        run.coincident += std::popcount(bits) >= 2;
        for (unsigned i = 0; i < layers; ++i) run.layers[i] += (bits >> i) & 1u;
      }
    });
  }

  void Finish() override {
    if (sampler.joinable()) {
      sampler.request_stop();
      sampler.join();
    }
    if (writer.joinable()) {
      {
        std::lock_guard lock(data->mutex);
        finished = true;
        if (data->totals.timeframes) ++data->totals.revision;
      }
      writer.request_stop();
      writer.join();
    }
    TDirectory::TContext context;
    TFile file(cfg.output.c_str(), "CREATE");
    if (file.IsZombie()) throw std::runtime_error("Cannot create MOSAIX monitoring ROOT: " + cfg.output);
    auto write = [](const TH1& h) {
      if (h.Write() <= 0) throw std::runtime_error("Cannot write MOSAIX monitoring histogram");
    };
    if (!data->pending.empty()) throw std::runtime_error("Unfinished MOSAIX track parents at EOS");
    visitOtherHistograms(write);
    visitMaps([&](SpatialMap& map) { write(*map.hist); });
    auto summary = hotChannels.summary();
    if (displayMask.changed()) summary["monitoring_mask"] = displayMask.status(false);
    if (TObjString(summary.dump().c_str()).Write("hot_channels") <= 0)
      throw std::runtime_error("Cannot write MOSAIX hot channel candidates");
    if (data->totals.tracks) data->totals.timeframeTracks.write();
    const auto& totals = data->totals;
    if (totals.tracks && TObjString(nlohmann::json(*totals.tracks).dump().c_str()).Write("track_summary") <= 0)
      throw std::runtime_error("Cannot write MOSAIX track summary");
    if (totals.activeLayerMask && totals.activeLayerMask != mosaix_layers::legacyMask &&
        TObjString(std::to_string(totals.activeLayerMask).c_str()).Write("active_layer_mask") <= 0)
      throw std::runtime_error("Cannot write active layer mask");
    file.Close();
    if (file.TestBit(TFile::kWriteError)) throw std::runtime_error("MOSAIX monitoring ROOT write failed");
  }

private:
  template <typename Visitor>
  void visitOtherHistograms(Visitor visit) const {
    data->visitTracks(visit);
    visit(*quality);
    visit(*rawHitsPerTF);
    for (const auto& hist : rawHitsByLayer) visit(*hist);
    visit(*layerQuality);
    visit(*maskCounts);
    for (const auto& plots : windowsByLayer) {
      if (plots.delta) {
        visit(*plots.delta);
        visit(*plots.trend);
      }
    }
  }

  template <typename Visitor>
  void visitMaps(Visitor visit) {
    for (auto& map : maps) visit(map);
    for (unsigned layer = 0; layer < pairs.size(); ++layer) {
      visit(xx[layer]);
      visit(yy[layer]);
      auto& plots = windowsByLayer[layer];
      if (!plots.x[0].hist) continue;
      for (unsigned radius = 0; radius <= 2; ++radius) {
        visit(plots.x[radius]);
        visit(plots.y[radius]);
      }
    }
  }

  mosaix::monitoring::Snapshot capture(std::uint64_t previous) {
    mosaix::monitoring::Snapshot copy;
    TDirectory::TContext context(nullptr);
    const auto waiting = std::chrono::steady_clock::now();
    std::lock_guard lock(data->mutex);
    const auto locked = std::chrono::steady_clock::now();
    const auto& totals = data->totals;
    if (!finished && displayMask.update(cfg.snapshots.directory, totals.timeframes, layers)) {
      visitMaps([](SpatialMap& map) { map.hist->Reset(); });
      requireCheckpoint = true;
      ++data->totals.revision;
    }
    if (totals.revision == previous) return copy;
    copy.revision = totals.revision;
    copy.tracks = totals.tracks;
    copy.hotChannels = hotChannels.summary();
    copy.monitoringMask = displayMask.status(!finished);
    copy.timeframeTracks = totals.timeframeTracks;
    copy.captured = std::chrono::system_clock::now();
    copy.timeframes = totals.timeframes;
    copy.activeLayerMask = totals.activeLayerMask;
    copy.versions = totals.versions;
    copy.runs = totals.runs;
    // If capture or publication failed, never publish a patch with a gap.
    bool full = !recordChanges || finished || requireCheckpoint ||
                previous != lastCapture || sinceFull + 1 >= cfg.snapshots.fullEvery;
    requireCheckpoint = true;
    auto cloneHistogram = [&](const TH1& hist) {
      std::unique_ptr<TH1> clone(static_cast<TH1*>(hist.Clone()));
      if (!clone) throw std::runtime_error("Failed to clone MOSAIX histogram");
      clone->SetDirectory(nullptr);
      copy.histograms.push_back(std::move(clone));
    };
    visitOtherHistograms(cloneHistogram);
    // A paused browser can request the whole chain. Bound the data even
    // during bursts, leaving room for up to 31 headers in the server limit.
    if (!full) {
      visitMaps([&](SpatialMap& map) {
        if (full) return;
        copy.patches.push_back(map.changes.take(*map.hist));
        patchBytes += copy.patches.back().words.size() * sizeof(std::uint32_t);
        if (patchBytes > 16u * 1024u * 1024u) full = true;
      });
    }
    if (full) {
      copy.patches.clear();
      patchBytes = 0;
      visitMaps([&](SpatialMap& map) {
        cloneHistogram(*map.hist);
        map.changes.clear();
      });
    }
    lastCapture = copy.revision;
    sinceFull = full ? 0 : sinceFull + 1;
    requireCheckpoint = false;
    copy.lockWait = locked - waiting;
    copy.lockHeld = std::chrono::steady_clock::now() - locked;
    return copy;
  }

  // Log observed windows only: zero suppression prevents reconstructing
  // absent windows from hit metadata. Never infer a missing window as an error.
  void logRejected(const Info& tf,
                   const eicrecon::telescope::splitting::MosaixTimeframeSelection& selection,
                   int run, const std::array<std::size_t, mosaix_layers::maxCount>& before,
                   std::optional<std::uint64_t> offset) const {
    using Json = nlohmann::json;
    namespace splitting = eicrecon::telescope::splitting;
    const auto tick = [](const Info::Tick& t) {
      return Json::array({t.numerator, t.denominator});
    };
    const auto now = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    const char* basis = tf.timeBasis == Info::TimeBasis::BoardTicks ? "board_ticks" :
        tf.timeBasis == Info::TimeBasis::DirectNominalWindow ? "direct_nominal_window" : "tf_relative_window";
    Json row{{"run_id", cfg.snapshots.runId}, {"run_number", run}, {"timeframe_id", tf.index},
        {"processing_unix_ms", now}, {"reason",
        selection.reason == splitting::MosaixTimeframeSelection::Reason::MaxRawHitsExceeded ?
            "MaxRawHitsExceeded" : "Unknown"}, {"raw_hits", selection.nRawHits},
        {"raw_hits_by_layer", std::vector<std::size_t>(before.begin(), before.begin() + layers)},
        {"max_raw_hits_per_tf", cfg.maxRawHitsPerTF},
        {"active_layer_mask", tf.activeLayerMask},
        {"time_basis", basis}, {"acquisition_window_offset", nullptr}};
    if (offset) row["acquisition_window_offset"] = *offset;
    if (tf.triggerIds) row["trigger_ids"] = *tf.triggerIds;
    if (tf.timeBasis == Info::TimeBasis::BoardTicks) {
      row["tf_start_board_ticks"] = tf.start;
      row["tf_end_board_ticks"] = tf.end;
      row["board_hz"] = tf.boardHz;
    }
    std::vector<std::set<Json>> observed(layers);
    for (const auto& hit : tf.hits) {
      Json w;
      if (hit.nominal) {
        const auto& n = *hit.nominal;
        w = {{"relative_window_id", n.relativeWindow},
             {"absolute_window_id", nullptr},
             {"start_seconds_rational", tick(n.startSeconds)},
             {"duration_seconds_rational", tick(n.durationSeconds)}};
        if (n.absoluteWindow) w["absolute_window_id"] = *n.absoluteWindow;
        if (tf.timeBasis == Info::TimeBasis::TfRelativeWindow && offset &&
            n.relativeWindow <= UINT64_MAX - *offset) {
          const auto id = *offset + n.relativeWindow;
          w["acquisition_window_id"] = id;
          if (n.durationSeconds.denominator)
            w["acquisition_elapsed_seconds"] = double(id) * n.durationSeconds.numerator /
                n.durationSeconds.denominator;
        }
      } else {
        w = {{"window_id", nullptr}, {"start_board_ticks_rational", tick(hit.start)},
             {"end_board_ticks_rational", nullptr}};
        if (hit.end) w["end_board_ticks_rational"] = tick(*hit.end);
      }
      observed.at(hit.layer).insert(std::move(w));
    }
    row["observed_windows_by_layer"] = observed;
    // One machine-readable line in the existing EICrecon run log.
    std::osyncstream(std::cerr) << "MosaixRejectedTF " << row.dump() << std::endl;
  }

  struct WindowPlots {
    std::array<SpatialMap, 3> x, y;
    std::unique_ptr<TH1D> delta;
    std::unique_ptr<TH2D> trend;
  };
  Configuration cfg;
  const unsigned layers;
  const std::vector<CorrelationPair> pairs;
  std::vector<WindowPlots> windowsByLayer;
  // MXTF carries only TF-local IDs. Read a monotonic log once, retaining only
  // entries for earlier parents still in flight on other JANA workers.
  std::ifstream acquisition;
  std::map<std::uint64_t, std::uint64_t> pending;
  std::uint64_t nextIndex = 0;
  bool invalidLog = false;

  std::optional<std::uint64_t> acquisitionOffset(const Info& tf, int run) {
    if (tf.timeBasis == Info::TimeBasis::DirectNominalWindow) return 0;
    if (tf.timeBasis != Info::TimeBasis::TfRelativeWindow) return {};
    if (cfg.windowsPerTF) {
      if (tf.index > UINT64_MAX / cfg.windowsPerTF ||
          std::ranges::any_of(tf.hits, [&](const auto& hit) {
            return hit.nominal && hit.nominal->relativeWindow >= cfg.windowsPerTF;
          })) return {};
      return tf.index * cfg.windowsPerTF;
    }
    if (cfg.acquisitionLog.empty() || invalidLog) return {};
    try {
      if (!acquisition.is_open()) acquisition.open(cfg.acquisitionLog);
      while (nextIndex <= tf.index) {
        std::string line;
        if (!std::getline(acquisition, line)) throw std::runtime_error("Missing TF origin");
        const auto row = nlohmann::json::parse(line);
        const auto& origin = row.at("offset");
        if (row.at("run_id") != cfg.snapshots.runId || row.at("run_number") != run ||
            row.at("timeframe_id") != nextIndex || !origin.is_number_unsigned())
          throw std::runtime_error("Inconsistent TF origin");
        pending.emplace(nextIndex++, origin.get<std::uint64_t>());
      }
      auto entry = pending.extract(tf.index);
      if (!entry.empty()) return entry.mapped();
    } catch (const std::exception& error) {
      invalidLog = true;
      std::cerr << "MosaixMonitoring: acquisition time unavailable: " << error.what() << '\n';
    }
    return {};
  }

  void correlateWindows(unsigned layer, const std::vector<Hit>& reference,
                        const std::vector<Hit>& other, std::optional<std::uint64_t> offset) {
    auto& plots = windowsByLayer[layer];
    if (!plots.x[0].hist) {
      requireCheckpoint = true;
      const auto& suffix = pairs[layer].suffix;
      if (pairs[layer].timing) {
        plots.delta = histogram<TH1D>(("delta_window" + suffix).c_str(),
            "All TF pairs;Target - reference [windows];Hit pairs", 65, -32.5, 32.5);
        plots.trend = histogram<TH2D>(("delta_time" + suffix).c_str(),
            "All TF pairs;Acquisition elapsed [s];Target - reference [windows]", 256, 0., 0.0128, 65, -32.5, 32.5);
        plots.trend->SetCanExtend(TH1::kXaxis);
      }
      for (unsigned radius = 0; radius <= 2; ++radius) {
        const auto tag = "_w" + std::to_string(radius) + suffix;
        plots.x[radius].hist = histogram<TH2D>(("corr_x" + tag).c_str(),
            "Window correlation;Reference X [mm];Layer X [mm]",
            cfg.xBins, cfg.xMin, cfg.xMax, cfg.xBins, cfg.xMin, cfg.xMax);
        plots.y[radius].hist = histogram<TH2D>(("corr_y" + tag).c_str(),
            "Window correlation;Reference Y [mm];Layer Y [mm]",
            cfg.yBins, cfg.yMin, cfg.yMax, cfg.yBins, cfg.yMin, cfg.yMax);
      }
    }
    // Relative IDs already span Window16 wrap. TF boundaries are not cyclic.
    // Subtract before conversion to preserve small differences above 2^53.
    for (const auto& ref : reference) {
      if (!ref.relative) continue;
      const bool timed = offset && ref.windowSeconds > 0 && *ref.relative <= UINT64_MAX - *offset;
      const double elapsed = timed ? (*offset + *ref.relative) * ref.windowSeconds : 0.;
      for (const auto& target : other) {
        if (!target.relative) continue;
        const auto a = *ref.relative, b = *target.relative;
        const auto distance = b >= a ? b - a : a - b;
        const double delta = (b >= a ? 1. : -1.) * distance;
        if (plots.delta) plots.delta->Fill(delta);
        if (timed && plots.trend) plots.trend->Fill(elapsed, delta);
        if (ref.hidden || target.hidden) continue;
        for (auto radius = distance; radius <= 2; ++radius) {
          plots.x[radius].fill(ref.x, target.x, recordChanges);
          plots.y[radius].fill(ref.y, target.y, recordChanges);
        }
      }
    }
  }

  void correlate(unsigned layer, const std::vector<Hit>& reference, const std::vector<Hit>& other) {
    // Visit starts in order and retain only intervals that still overlap the
    // current start. An endpoint touching a start has no overlap.
    std::vector<std::pair<unsigned, const Hit*>> ordered;
    for (const auto& hit : reference) if (!hit.hidden && hit.time) ordered.emplace_back(0, &hit);
    for (const auto& hit : other) if (!hit.hidden && hit.time) ordered.emplace_back(1, &hit);
    std::ranges::sort(ordered, [](const auto& a, const auto& b) {
      return a.second->time->start < b.second->time->start;
    });
    std::array<std::multimap<Time, const Hit*>, 2> active;
    for (const auto& [side, hit] : ordered) {
      auto& opposite = active[1 - side];
      opposite.erase(opposite.begin(), opposite.upper_bound(hit->time->start));
      for (const auto& [end, match] : opposite) {
        const Hit& ref = side == 0 ? *hit : *match;
        const Hit& target = side == 0 ? *match : *hit;
        xx[layer].fill(ref.x, target.x, recordChanges);
        yy[layer].fill(ref.y, target.y, recordChanges);
      }
      active[side].emplace(hit->time->end, hit);
    }
  }

  mosaix::monitoring::HotChannels hotChannels;
  mosaix::monitoring::MonitoringMask displayMask;
  bool finished = false;
  std::shared_ptr<mosaix::monitoring::MonitoringState> data;
  std::unique_ptr<TH1D> quality, rawHitsPerTF;
  std::vector<std::unique_ptr<TH1D>> rawHitsByLayer;
  std::unique_ptr<TH2D> layerQuality, maskCounts;
  bool recordChanges = false, requireCheckpoint = true;
  std::uint64_t lastCapture = 0;
  std::size_t patchBytes = 0;
  int sinceFull = 0;
  std::vector<SpatialMap> maps;
  std::vector<SpatialMap> xx, yy;
  // Destroy first, so the capture callback cannot outlive any of its inputs.
  std::shared_ptr<mosaix::monitoring::RunStatistics> statistics;
  std::jthread writer, sampler;
};
// In the pinned JANA topology the Fold child port is routed to Map2 at the
// parent level. With a Timeslice processor present, that hands it a recycled
// PhysicsEvent instead of the released parent. Route the released parent to
// the same processor queue as zero-child parents and recycle the child.
void routeParentTimeslices(JTopologyBuilder& topology) {
  JArrow* fold = nullptr;
  JArrow* unfold = nullptr;
  JArrow* map = nullptr;
  for (auto* arrow : topology.arrows) {
    if (arrow->get_name() == "TimesliceFold") fold = arrow;
    if (arrow->get_name() == "TimesliceUnfold") unfold = arrow;
    if (arrow->get_name() == "TimesliceMap2") map = arrow;
  }
  if (!fold || !unfold || !map) return;
  const auto* parentQueue = map->get_port(JEventMapArrow::EVENT_IN).queue;
  auto& child = fold->get_port(JFoldArrow::CHILD_OUT);
  auto& parent = fold->get_port(JFoldArrow::PARENT_OUT);
  if (parentQueue && child.queue == parentQueue &&
      unfold->get_port(JUnfoldArrow::REJECTED_PARENT_OUT).queue == parentQueue &&
      parent.pool && !parent.queue) {
    auto* childPool = unfold->get_port(JUnfoldArrow::CHILD_IN).pool;
    if (!childPool) throw std::runtime_error("MOSAIX monitoring cannot locate the PhysicsEvent pool");
    parent.pool = nullptr;
    parent.queue = child.queue;
    child.queue = nullptr;
    child.pool = childPool;
  }
}

}

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  Configuration cfg;
  cfg.snapshots.layerCount = mosaix_layers::configured(app->GetJParameterManager());
  app->SetDefaultParameter("MosaixMonitoring:audit", cfg.auditPath, "Optional run, TF ID and alignment log");
  app->SetDefaultParameter("MosaixMonitoring:output", cfg.output, "New ROOT output file");
  app->SetDefaultParameter("MosaixMonitoring:windowsPerTF", cfg.windowsPerTF,
                           "Known fixed MXTF stride in windows (zero disables)");
  app->SetDefaultParameter("MosaixMonitoring:acquisitionLog", cfg.acquisitionLog,
                           "MXTF acquisition window offsets from the matching sender");
  app->SetDefaultParameter("MosaixMonitoring:referenceLayer", cfg.reference, "Correlation reference layer (zero-based)");
  app->SetDefaultParameter("MosaixMonitoring:xBins", cfg.xBins, "Number of transverse X bins");
  app->SetDefaultParameter("MosaixMonitoring:xMin", cfg.xMin, "Lower transverse X bound in mm");
  app->SetDefaultParameter("MosaixMonitoring:xMax", cfg.xMax, "Upper transverse X bound in mm");
  app->SetDefaultParameter("MosaixMonitoring:yBins", cfg.yBins, "Number of transverse Y bins");
  app->SetDefaultParameter("MosaixMonitoring:yMin", cfg.yMin, "Lower transverse Y bound in mm");
  app->SetDefaultParameter("MosaixMonitoring:yMax", cfg.yMax, "Upper transverse Y bound in mm");
  app->SetDefaultParameter("MosaixMonitoring:snapshotEnabled", cfg.snapshots.enabled, "Publish ROOT snapshots");
  app->SetDefaultParameter("MosaixMonitoring:fullSnapshotEvery", cfg.snapshots.fullEvery,
                           "Complete ROOT every N publications (1..32), including first and final");
  app->SetDefaultParameter("MosaixMonitoring:snapshotTiming", cfg.snapshots.timing,
                           "Log event-lock wait, hold and snapshot publication times");
  app->SetDefaultParameter("MosaixMonitoring:snapshotIntervalSeconds", cfg.snapshots.intervalSeconds,
                           "Delay between snapshot writes in seconds");
  app->SetDefaultParameter("MosaixMonitoring:snapshotDirectory", cfg.snapshots.directory,
                           "Dedicated directory for ROOT snapshots and latest.json");
  app->SetDefaultParameter("MosaixMonitoring:snapshotRetentionSeconds", cfg.snapshots.retentionSeconds,
                           "Keep superseded snapshots for at least this many seconds");
  bool statistics = cfg.snapshots.enabled;
  app->SetDefaultParameter("MosaixMonitoring:statisticsEnabled", statistics, "Sample per-run statistics");
  if (statistics) app->ProvideService(std::make_shared<mosaix::monitoring::RunStatistics>());
  auto state = std::make_shared<mosaix::monitoring::MonitoringState>(cfg.snapshots.layerCount);
  app->Add(new MosaixMonitoring(std::move(cfg), state));
  mosaix::monitoring::configureTracks(app, state);
  auto topology = app->GetService<JTopologyBuilder>();
  topology->set_configure_fn([previous = topology->m_configure_topology](JTopologyBuilder& builder) {
    if (previous) previous(builder);
    else builder.attach_level(JEventLevel::Run, nullptr, nullptr);
    routeParentTimeslices(builder);
  });
}
