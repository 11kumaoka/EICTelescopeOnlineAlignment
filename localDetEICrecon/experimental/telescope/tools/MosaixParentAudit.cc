// Optional Timeslice-only validation sink. No unfolding or hit selection.
#include "MosaixTimeframeInfo.h"
#include "../splitting/MosaixClusterLinks.h"
#include "../splitting/MosaixPixelMask.h"
#include "../splitting/MosaixTimeframeSelection.h"
#include "../alignment/AlignmentContextFactory.h"
#include <chrono>
#include <cmath>
#include <edm4eic/TrackerHitCollection.h>
#include <mutex>
#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <JANA/JEventProcessor.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <podio/Frame.h>
#include <nlohmann/json.hpp>
#include <fstream>
#include <stdexcept>

namespace {
class MosaixParentAudit final : public JEventProcessor {
  std::ofstream output, timing;
  const bool checkRecHits, exportWindows;
public:
  MosaixParentAudit(const std::string& path, const std::string& timingPath, bool check, bool windows)
      : checkRecHits(check || windows), exportWindows(windows) {
    SetLevel(JEventLevel::Timeslice);
    output.exceptions(std::ios::failbit | std::ios::badbit);
    output.open(path, std::ios::out | std::ios::app);
    if (!timingPath.empty()) {
      timing.exceptions(std::ios::failbit | std::ios::badbit);
      timing.open(timingPath, std::ios::out | std::ios::app);
    }
  }
  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* frame = event->GetSingle<podio::Frame>();
    const auto& header = event->GetCollection<edm4hep::EventHeader>("EventHeader")->at(0);
    const auto* hits = event->GetCollection<edm4eic::RawTrackerHit>("MosaixRawHits");
    const auto* parent = event->GetSingle<eic::telescope::streaming::MosaixTimeframeInfo>();
    if (parent->index != event->GetEventNumber() || parent->hits.size() != hits->size() ||
        event->GetLevel() != JEventLevel::Timeslice ||
        event->GetEventNumber() != header.getEventNumber() ||
        event->GetRunNumber() != header.getRunNumber())
      throw std::runtime_error("unexpected parent identity");
    const auto arrived = std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
    using Basis = eic::telescope::streaming::MosaixTimeframeInfo::TimeBasis;
    if (parent->timeBasis != Basis::BoardTicks) {
      if (header.getTimeStamp() != 0 || parent->boardHz != 0)
        throw std::runtime_error("nominal-window parent has a board timestamp");
      if ((parent->timeBasis == Basis::DirectNominalWindow) != parent->triggerIds.has_value())
        throw std::runtime_error("unexpected nominal-window trigger IDs");
      for (const auto& hit : parent->hits)
        if (!hit.nominal || !hit.nominal->startSeconds.denominator ||
            !hit.nominal->durationSeconds.numerator ||
            !hit.nominal->durationSeconds.denominator ||
            (parent->timeBasis == Basis::DirectNominalWindow) !=
                hit.nominal->absoluteWindow.has_value())
          throw std::runtime_error("nominal-window hit lost timing or provenance");
    }
    auto values = nlohmann::json::array();
    for (const auto hit : *hits)
      values.push_back({hit.getCellID(), hit.getCharge(), hit.getTimeStamp()});
    const auto metadata = frame->getParameter<std::string>("MosaixTimeframe").value();
    auto record = nlohmann::json::array({header.getEventNumber(), header.getRunNumber(),
        header.getTimeStamp(), header.getWeight(), values, metadata});
    if (parent->timeBasis == Basis::TfRelativeWindow) {
      auto windows = nlohmann::json::array();
      for (const auto& hit : parent->hits) {
        const auto& w = hit.nominal.value();
        windows.push_back({hit.layer, w.relativeWindow, w.startSeconds.numerator,
                           w.startSeconds.denominator, w.durationSeconds.numerator,
                           w.durationSeconds.denominator});
      }
      record.push_back(windows);
      const auto assignments = event->Get<telescope::GeometryAlignmentService::Assignment>(
          telescope::kMosaixAlignmentAssignment, false);
      if (!assignments.empty()) {
        if (assignments.size() != 1 || !assignments.front()->snapshot)
          throw std::runtime_error("invalid parent alignment assignment");
        record.push_back({assignments.front()->sequence, assignments.front()->snapshot->version});
      }
    }
    if (checkRecHits) {
      const auto* rec = event->GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
      // MOSAIX extension: verify a complete partition, including duplicate
      // pixels, while preserving the original one-to-one audit when disabled.
      using namespace eicrecon::telescope::splitting;
      const auto tables = event->Get<MosaixClusterLinks>(clusterTag, false);
      const auto* links = tables.empty() ? nullptr : tables.front();
      const auto* selection = event->GetSingleStrict<MosaixTimeframeSelection>(selectionTag);
      if (selection->nRawHits != hits->size() || (!selection->accepted && !rec->empty()))
        throw std::runtime_error("MOSAIX selection mismatch");
      const auto selectedHits = selection->accepted ? hits->size() : 0;
      std::vector<bool> seen(selectedHits);
      const auto masked = event->Get<MosaixMaskedHits>(maskedTag);
      if (masked.size() > 1) throw std::runtime_error("Multiple pixel mask results");
      if (!masked.empty())
        for (auto index : masked.front()->indices) seen.at(index) = true;
      const auto kept = selectedHits - (masked.empty() ? 0 : masked.front()->indices.size());
      size_t next = 0;
      auto samples = nlohmann::json::array();
      auto clusters = nlohmann::json::array();
      if (tables.size() > 1 || rec->size() != (links ? links->members.size() : kept))
        throw std::runtime_error("MOSAIX RecHit count mismatch");
      for (size_t i = 0; i < rec->size(); ++i) {
        const auto hit = rec->at(i);
        const auto raw = hit.getRawHit();
        const auto pos = hit.getPosition();
        size_t first;
        if (links) {
          const auto& members = links->members.at(i);
          first = members.at(0);
          for (auto idx : members) {
            if (seen.at(idx)) throw std::runtime_error("Duplicate MOSAIX cluster member");
            seen[idx] = true;
          }
          clusters.push_back({{"members", members}, {"position", {pos.x, pos.y, pos.z}},
                              {"time", hit.getTime()}, {"timeError", hit.getTimeError()}});
        } else {
          while (next < seen.size() && seen[next]) ++next;
          first = next++;
          seen.at(first) = true;
        }
        if (!raw.isAvailable() || raw.getObjectID() != hits->at(first).getObjectID() ||
            hit.getCellID() != raw.getCellID() || !std::isfinite(pos.x) ||
            !std::isfinite(pos.y) || !std::isfinite(pos.z))
          throw std::runtime_error("Invalid MOSAIX RecHit position or RawHit relation");
        if (exportWindows) {
          // Offline diagnostic for unclustered, synchronized nominal integration windows.
          const auto& w = parent->hits.at(first);
          if (links || !w.nominal)
            throw std::runtime_error("Expected unclustered nominal-window RecHits");
          if (w.late) continue;
          const auto& start = w.nominal->startSeconds;
          const auto& width = w.nominal->durationSeconds;
          samples.push_back({{"layer",w.layer},{"cell",hit.getCellID()},{"xyz",{pos.x,pos.y,pos.z}},
                             {"start",{start.numerator,start.denominator}},
                             {"duration",{width.numerator,width.denominator}}});
        }
      }
      record.push_back({{"rec_hits", rec->size()}});
      if (!masked.empty()) record.back()["masked_indices"] = masked.front()->indices;
      if (exportWindows) {
        if (!event->Get<telescope::GeometryAlignmentService::Assignment>(
                telescope::kMosaixAlignmentAssignment, false).empty())
          throw std::runtime_error("Window export requires a static offline geometry");
        record = {{"tf",parent->index},{"run",event->GetRunNumber()},{"version",0},
                  {"hits",std::move(samples)}};
      }
      if (links) {
        for (bool found : seen)
          if (!found) throw std::runtime_error("Missing MOSAIX cluster member");
        record.back()["clusters"] = std::move(clusters);
      }
    }
    std::lock_guard<std::mutex> lock(mutex);
    output << record.dump() << std::endl;
    if (timing.is_open())
      timing << header.getEventNumber() << ' ' << arrived << '\n';
  }
private:
  std::mutex mutex;
};
} // namespace

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  std::string path, timing;
  app->SetDefaultParameter("mosaix_audit:output", path, "Parent JEvent validation JSONL");
  if (path.empty()) throw std::runtime_error("set mosaix_audit:output");
  app->SetDefaultParameter("mosaix_audit:timing_output", timing, "Optional monotonic receive times");
  bool checkRecHits = false;
  app->SetDefaultParameter("mosaix_audit:check_rec_hits", checkRecHits,
                           "Verify parent MosaixRecHits and their RawHit relations");
  bool windows = false;
  app->SetDefaultParameter("mosaix_audit:export_windows", windows,
                           "Export static RecHits and nominal integration windows for offline alignment");
  app->Add(new MosaixParentAudit(path, timing, checkRecHits, windows));
}
