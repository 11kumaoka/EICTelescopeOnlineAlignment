#include "../monitoring/RunStatistics.h"
// MOSAIX alignment, one official double precision record per selected track.
#include "AlignmentContextFactory.h"
#include "VersionedMille.h"
#include "MosaixParameters.h"
#ifdef TELESCOPE_MILLE_ZMQ
#include "MosaixIdentity.h"
#include "MosaixTrackSet.h"
#endif
#include "../splitting/MosaixAlignmentSelection.h"
#include "../splitting/MosaixCandidatePaths.h"
#include <chrono>
#include <optional>
#include "MosaixFitReference.h"
#include "MosaixCellID.h"

#include <ActsExamples/EventData/IndexSourceLink.hpp>
#include <ActsExamples/EventData/Track.hpp>
#include <DDRec/CellIDPositionConverter.h>
#include <JANA/JApplication.h>
#include <JANA/JEventProcessor.h>
#include <Mille/MilleRecord.h>
#include <algorithms/geo.h>
#include <edm4eic/Measurement2DCollection.h>
#include <nlohmann/json.hpp>
#include <podio/Frame.h>
#include <services/geometry/acts/ACTSGeo_service.h>

#include <array>
#include <filesystem>
#include <fstream>
#include <map>
#include <mutex>
#include <set>

namespace eicrecon::telescope {
namespace {
using Json = nlohmann::json;
using Alignment = ::telescope::GeometryAlignmentService;

template<class Derived>
Json matrix(const Eigen::MatrixBase<Derived>& m) {
  Json result = Json::array();
  for (int i = 0; i < m.rows(); ++i) {
    Json row = Json::array();
    for (int j = 0; j < m.cols(); ++j) row.push_back(m(i,j));
    result.push_back(std::move(row));
  }
  return result;
}

struct Sensor {
  int layer, tile;
  const Acts::Surface* surface;
  std::vector<int> labels;
};

auto nowNs() {
  using namespace std::chrono;
  return duration_cast<nanoseconds>(system_clock::now().time_since_epoch()).count();
}

struct Batch {
#ifdef TELESCOPE_MILLE_ZMQ
  versioned::VersionBatch current;
  MosaixSetSpan span;
  std::string snapshotHash;
  std::vector<double> layerXmm;
  uint64_t resolved = 0;
  std::map<std::string, uint64_t> rejected{{"outlier",0}, {"invalidState",0},
                                           {"measurementCount",0}, {"duplicateLayer",0}};
  int64_t lastUpdate = 0;
#endif
  std::unique_ptr<MilleRecordOutput> writer;
  uint64_t count = 0;
};

struct Row {
  double residual;
  std::vector<double> local, global;
  std::vector<int> labels;
};

class MosaixMilleProcessor final : public JEventProcessor {
  std::filesystem::path directory;
  bool diagnostics, auditFailures;
  size_t batchSize;
  std::optional<uint64_t> run;
  Json identity;
#ifdef TELESCOPE_MILLE_ZMQ
  std::string runId;
  uint64_t maxSetWindows = 0;
  std::string acquisitionPath;
  std::ifstream acquisition;
  MosaixSetClock clock;

  void seal(Alignment::Version version, Batch& state, bool timedOut = false) {
    auto& current = state.current;
    const auto target = timedOut ? current.events.size() : batchSize;
    const bool full = current.events.size() == target;
    Json receipt = {{"schema","mosaix-versioned-mille-batch-v1"},
        {"identity",identity},{"snapshot_sha256",state.snapshotHash},{"run_id",runId},
        {"fit_id",::telescope::mosaixDigest(Json::array({runId,*run,state.snapshotHash,current.ordinal}))},
        {"parent_version",version},{"version",version},{"run_number",*run},{"batch_size",target},
        {"status",full ? "pending" : "incomplete"},{"applied",false},{"sealed_unix_ns",nowNs()}};
    // Anchor the no-fixed-plane constraints to the ACTS snapshot of THIS fit.
    if (::telescope::mosaixFixedLayers(identity).empty()) receipt["layer_x_mm"] = state.layerXmm;
    if (maxSetWindows) {
      receipt.update({{"track_limit",batchSize},{"max_set_windows",maxSetWindows},
                      {"first_window",state.span.first.value()},{"last_window",state.span.last},
                      {"close_reason", timedOut ? "time" : (full ? "count" : "end")}});
    }
    versioned::publish(current, target, std::move(receipt));
    if (full) {
      current.events.clear();
      state.span = {};
      ++current.ordinal;
      state.lastUpdate = 0;
    }
  }

  void monitor(Alignment::Version version, Batch& state, bool eos) {
    auto stamp = nowNs();
    if (!eos && stamp-state.lastUpdate < 50000000) return;
    state.lastUpdate = stamp;
    auto n = state.current.events.size();
    if (identity.value("require_endpoints", false)) state.rejected.try_emplace("missingEndpoint", 0);
    Json stats = {{"run_number",*run},{"version",version},{"resolved_tracks",state.resolved},
         {"accepted_tracks",state.count},{"acceptance",state.resolved ? double(state.count)/state.resolved : 0.},
         {"rejected",state.rejected},{"batch_sequence",state.current.ordinal},{"batch_tracks",n},
         {"batch_size",batchSize},{"remaining_tracks",batchSize-n},{"eos",eos},{"updated_unix_ns",stamp}};
    if (maxSetWindows) stats["max_set_windows"] = maxSetWindows;
    versioned::replaceJson(directory / ("v"+std::to_string(version)+".stats.json"), stats);
  }
#endif
  std::mutex mutex;
  std::vector<::telescope::MosaixParameter> parameters;
  std::vector<int> activeLayers;
  std::map<uint64_t, Sensor> sensors;
  std::map<Alignment::Version, Batch> batches;
  std::ofstream journal;

  void initializeSensors(const ActsGeometryProvider& geometry) {
    requireDeterministicGeometry(geometry);
    auto manager = GetApplication()->GetJParameterManager();
#ifdef TELESCOPE_MILLE_ZMQ
    if (batchSize) {
      identity = ::telescope::mosaixIdentity(*GetApplication(), false);
      runId = manager->GetParameterValue<std::string>("telescope_zmq_source:run_id");
    } else
#endif
    {
      identity = ::telescope::mosaixSettings(manager->GetParameterValue<std::string>("MosaixSplitting:alignmentConfig"));
    }
    if (auditFailures) identity["derivative_failure_audit"] = true;
    parameters = ::telescope::mosaixModel(identity.value("mode","yz"));
    const auto targets = ::telescope::mosaixTargets(identity);
    activeLayers = ::telescope::mosaixActiveLayers(identity);
    const auto& geo = algorithms::GeoSvc::instance();
    const auto* decoder = geo.detector()->readout("MosaixHits").idSpec().decoder();
    const auto converter = geo.cellIDPositionConverter();
    std::set<uint64_t> surfaces;
    Json mapping = Json::array();
    const auto physicalLayers = mosaix_layers::configured(manager);
    if (static_cast<unsigned>(activeLayers.back()) >= physicalLayers)
      throw std::runtime_error("MOSAIX alignment layer outside geometry");
    for (int layer = 0; layer < static_cast<int>(physicalLayers); ++layer) {
      for (int tile = 0; tile < 12; ++tile) {
        const auto id = eic::telescope::streaming::mosaixCellID(layer, tile, 0, 0);
        const auto* volume = converter->findContext(id);
        if (!volume || volume->identifier != id || decoder->get(id, "layer") != layer ||
            decoder->get(id, "sensor") != tile + 1)
          throw std::runtime_error("MOSAIX DD4hep volume/CellID mismatch");
        const auto* surface = geometry.surfaceMap().at(id);
        if (!surface || !surfaces.insert(surface->geometryId().value()).second)
          throw std::runtime_error("Missing or duplicate MOSAIX ACTS surface");
        Sensor sensor{layer, tile, surface, {}};
        Json labels = Json::object();
        if (std::binary_search(targets.begin(),targets.end(),layer)) {
          for (const auto& p : parameters) {
            sensor.labels.push_back(p.label(layer));
            labels[p.name] = p.label(layer);
          }
        }
        sensors.emplace(id, sensor);
        mapping.push_back({{"layer", layer}, {"tile", tile}, {"volume", id},
                           {"surface", surface->geometryId().value()}, {"labels", labels}});
      }
    }
    std::ofstream output;
    output.exceptions(std::ios::failbit | std::ios::badbit);
    output.open(directory / "surfaces.json");
    output << mapping.dump(2) << '\n';
    output.close();
  }

  template<class Track>
  void writeTrack(const Track& track, const edm4eic::Measurement2DCollection& measurements,
                  const ActsGeometryProvider& geometry, const ::telescope::EventAlignmentContext& context,
                  const MilleRecordMetadata& metadata, Json& report) {
    const auto& gctx = context.geometry;
    const auto converter = algorithms::GeoSvc::instance().cellIDPositionConverter();
    // Use the first active layer as the common local reference, independent of trajectory storage order.
    std::map<int, ActsExamples::ConstTrackStateProxy> states;
    std::vector<int> excluded;
    unsigned requiredMask = 0;
    for (int layer : activeLayers) requiredMask |= 1u << layer;
    const auto maxOutliers = identity.value("max_outliers", 0u);
    // Check the copied trajectory independently against the same immutable policy.
    const auto decision = alignmentDecision(track, [&](const ActsExamples::ConstTrackStateProxy& state)
        -> std::optional<unsigned> {
      if (!state.hasUncalibratedSourceLink() || !state.hasReferenceSurface()) return std::nullopt;
      const auto link = state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>();
      const auto measurement = measurements.at(link.index());
      if (measurement.getHits().size() != 1) return std::nullopt;
      const auto cell = measurement.getHits()[0].getCellID();
      const auto* volume = converter->findContext(cell);
      if (!volume) throw std::runtime_error("Missing MOSAIX volume");
      const auto& sensor = sensors.at(volume->identifier);
      if (sensor.surface != &state.referenceSurface() ||
          link.geometryId() != sensor.surface->geometryId() ||
          measurement.getSurface() != link.geometryId().value())
        throw std::runtime_error("Inconsistent MOSAIX track, measurement or surface");
      if (state.typeFlags().isOutlier()) excluded.push_back(sensor.layer);
      else if (!states.emplace(sensor.layer, state).second) return std::nullopt;
      return sensor.layer;
    }, requiredMask, identity.value("min_layers", 0u), identity.value("require_endpoints", false), maxOutliers);
    if (decision != AlignmentDecision::Accepted)
      throw std::runtime_error("Invalid MOSAIX alignment selection / active_layers configuration");
    if (maxOutliers) {
      std::vector<int> used;
      for (const auto& item : states) used.push_back(item.first);
      report["used_layers"] = used;
      report["excluded_layers"] = excluded;
    }
    // Keep the Eigen expressions below independent of the Track template argument.
    const Acts::BoundTrackParameters reference = mosaixFitReference(track, states, gctx, requiredMask);
    if (diagnostics) report["reference"] = matrix(reference.parameters().head<4>());
    std::vector<Row> rows;
    for (const auto& [layer, state] : states) {
      const auto link = state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>();
      const auto measurement = measurements.at(link.index());
      const auto cell = measurement.getHits()[0].getCellID();
      const auto& sensor = sensors.at(converter->findContext(cell)->identifier);
      const auto& surface = *sensor.surface;
      const auto projector = state.projectorSubspaceHelper<2>().projector();
      if (!projector.isApprox(Acts::Matrix<2,6>::Identity()))
        throw std::runtime_error("MOSAIX Mille requires loc0/loc1 measurements");
      const auto loc = measurement.getLoc();
      const Acts::Vector2 measured(loc.a, loc.b);
      const auto cov = measurement.getCovariance();
      Acts::SquareMatrix2 covariance;
      covariance << cov.xx, cov.xy, cov.xy, cov.yy;
      if (!covariance.allFinite() || !covariance.isApprox(state.calibratedCovariance<2>()) ||
          !measured.isApprox(state.calibrated<2>()))
        throw std::runtime_error("MOSAIX EDM/ACTS measurement mismatch");
      Eigen::LLT<Acts::SquareMatrix2> factor(covariance);
      if (factor.info() != Eigen::Success) throw std::runtime_error("Invalid MOSAIX covariance");
      // Unversioned set replays need the inverse whitening transform to
      // evaluate the held-out displacement in mm. Keep the binary unchanged.
      if (!batchSize && parameters.size() == 6) {
        const Acts::SquareMatrix2 lower = factor.matrixL();
        report["cholesky_mm"].push_back(Json::array({lower(0,0), lower(1,0), lower(1,1)}));
      }
      const Acts::SquareMatrix2 w = factor.matrixL().solve(Acts::SquareMatrix2::Identity());
      auto eq = nativeEquation(geometry, reference, surface, gctx);
      // The symmetric 6x2 layout has its layer origin at the current tile centroid.
      // A global left rotation also translates each tile by axis x lever.
      Acts::Vector3 pivot = Acts::Vector3::Zero();
      for (int tile=0; tile<12; ++tile) {
        auto id = eic::telescope::streaming::mosaixCellID(layer,tile,0,0);
        pivot += sensors.at(id).surface->localToGlobalTransform(gctx).translation();
      }
      pivot /= 12.;
      const Acts::Vector3 lever = surface.localToGlobalTransform(gctx).translation() - pivot;
      for (int axis=0; axis<3; ++axis)
        eq.global.col(3+axis) += eq.global.leftCols<3>() * Acts::Vector3::Unit(axis).cross(lever);
      const Acts::Vector2 residual = w * (measured - eq.prediction);
      const Acts::Matrix<2,4> local = w * eq.local;
      const Acts::Matrix<2,6> global = w * eq.global;
      if (!residual.allFinite() || !local.allFinite() || !global.allFinite())
        throw std::runtime_error("Non-finite MOSAIX equation");
      for (int i = 0; i < 2; ++i) {
        Row row{residual[i], {}, {}, sensor.labels};
        for (int j = 0; j < 4; ++j) row.local.push_back(local(i,j));
        if (!sensor.labels.empty())
          for (const auto& p : parameters) row.global.push_back(global(i,p.column));
        rows.push_back(std::move(row));
      }
      if (diagnostics) report["equations"].push_back({
          {"layer", layer}, {"tile", sensor.tile}, {"cell", cell}, {"source", link.index()},
          {"surface", surface.geometryId().value()}, {"transform", matrix(surface.localToGlobalTransform(gctx).matrix())},
          {"measurement", matrix(measured)}, {"covariance", matrix(covariance)},
          {"prediction", matrix(eq.prediction)}, {"local", matrix(eq.local)}, {"global", matrix(eq.global)}});
    }
    auto& batch = batches[context.version];
    auto* output = &batch.writer;
#ifdef TELESCOPE_MILLE_ZMQ
    auto& current = batch.current;
    if (batchSize) {
      auto snapshot = *gctx.maybeGet<Alignment::SnapshotPtr>();
      if (!current.writer) {
        current.snapshot = snapshot;
        current.stem = (directory / ("v"+std::to_string(context.version)+"-batch-"+
                                     std::to_string(current.ordinal))).string();
        versioned::reserve(current.stem+".partial.dat");
        current.writer = makeFileMilleRecordOutput(current.stem+".partial.dat");
      } else if (current.snapshot.lock() != snapshot) {
        throw std::runtime_error("Conflicting MOSAIX alignment snapshots");
      }
      output = &current.writer;
    }
#endif
    if (!*output)
      *output = makeFileMilleRecordOutput((directory / ("v" + std::to_string(context.version) + ".bin")).string());
    auto& record = (*output)->beginRecord(metadata);
    const std::vector<unsigned> indices{1,2,3,4};
    for (const auto& row : rows)
      record.addData(row.residual, 1., indices, row.local, row.labels, row.global);
    (*output)->commitRecord(rows.size());
    report["record"] = batch.count++;
  }

public:
  MosaixMilleProcessor(std::string path, bool audit, size_t size, bool failures,
                        uint64_t windowLimit, const std::string& logPath)
      : directory(std::filesystem::absolute(path)), diagnostics(audit), auditFailures(failures), batchSize(size) {
    if (windowLimit && (!batchSize || logPath.empty()))
      throw std::runtime_error("Timed MOSAIX track sets require versioned batches and acquisition origins");
#ifdef TELESCOPE_MILLE_ZMQ
    maxSetWindows = windowLimit;
    acquisitionPath = logPath;
#else
    if (batchSize) throw std::runtime_error("Batch mode requires TELESCOPE_BUILD_ZMQ_TRANSPORT");
#endif
    SetLevel(JEventLevel::PhysicsEvent);
    if (path.empty() || !std::filesystem::create_directory(directory))
      throw std::runtime_error("MosaixMille:output must name a new directory");
    journal.exceptions(std::ios::badbit | std::ios::failbit);
    journal.open(directory / "events.jsonl");
  }

  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* tracks = event->GetSingle<Acts::ConstVectorTrackContainer>("MosaixAlignmentActsTracks");
    const auto* states = event->GetSingle<Acts::ConstVectorMultiTrajectory>("MosaixAlignmentActsStates");
    const auto* measurements = event->GetCollection<edm4eic::Measurement2D>("MosaixMeasurements");
    const auto* context = event->GetSingle<::telescope::EventAlignmentContext>("TelescopeAlignment");
    const auto* snapshot = context->geometry.maybeGet<Alignment::SnapshotPtr>();
    const auto* assignment = event->GetParent(JEventLevel::Timeslice).GetSingle<Alignment::Assignment>(
        ::telescope::kMosaixAlignmentAssignment);
    const auto meta = Json::parse(event->GetSingle<podio::Frame>()->getParameter<std::string>("MosaixPhysicsEvent").value());
    if (!snapshot || !*snapshot || assignment->snapshot != *snapshot ||
        (*snapshot)->version != context->version || context->sequence != assignment->sequence ||
        meta.at("alignmentVersion") != context->version || meta.at("inputSequence") != context->sequence)
      throw std::runtime_error("MOSAIX alignment snapshot mismatch");

    const auto geometry = GetApplication()->GetService<ACTSGeo_service>()->actsGeoProvider();
    const Acts::TrackContainer container(*tracks, *states);
    const MilleRecordMetadata metadata{static_cast<uint64_t>(event->GetRunNumber()), event->GetEventNumber()};
    Json entry = {{"run", metadata.runNumber}, {"tf", meta.at("tfID")}, {"event", meta.at("eventID")},
                  {"sequence", context->sequence}, {"version", context->version}, {"tracks", Json::array()}};
    const auto* decisions = event->GetSingle<MosaixAlignmentDecisions>("MosaixAlignmentDecisions");
    std::lock_guard lock(mutex);
#ifdef TELESCOPE_MILLE_ZMQ
    auto& state = batches[context->version];
    auto before = state.count;
    // Selection copies accepted tracks in resolved order. ActsToTracks writes
    // that same resolved order, including tracks skipped by selection.
    std::vector<size_t> podioIndices;
    // Diagnostic rejections skip a record without shifting later PODIO indices.
    size_t derivativeFailures = 0;
    if (batchSize) {
      if (!run) run = metadata.runNumber;
      if (*run != metadata.runNumber) throw std::runtime_error("Use a new batch directory per run");
      entry["resolved_tracks"] = decisions->values.size();
      for (size_t index = 0; index < decisions->values.size(); ++index) {
        auto decision = decisions->values[index];
        ++state.resolved;
        switch (decision) {
          case AlignmentDecision::Accepted: podioIndices.push_back(index); break;
          case AlignmentDecision::MeasurementCount: ++state.rejected["measurementCount"]; break;
          case AlignmentDecision::Outlier: ++state.rejected["outlier"]; break;
          case AlignmentDecision::InvalidState: ++state.rejected["invalidState"]; break;
          case AlignmentDecision::DuplicateLayer: ++state.rejected["duplicateLayer"]; break;
          case AlignmentDecision::MissingEndpoint: ++state.rejected["missingEndpoint"]; break;
          case AlignmentDecision::NonFiniteDerivative: ++state.rejected["nonFiniteDerivative"]; break;
        }
      }
    }
#endif
    if (sensors.empty()) initializeSensors(*geometry);
    {
      unsigned expectedMask = 0;
      for (int layer : activeLayers) expectedMask |= 1u << layer;
      const auto* paths = event->GetSingle<splitting::MosaixCandidatePaths>("MosaixCandidatePaths");
      if (paths->activeLayerMask != expectedMask)
        throw std::runtime_error("MOSAIX Mille active_layers differs from MXTF mask");
    }
#ifdef TELESCOPE_MILLE_ZMQ
    if (batchSize && state.snapshotHash.empty()) {
      state.snapshotHash = ::telescope::mosaixSnapshot(identity, context->version, (*snapshot)->correction);
      state.layerXmm.assign(sensors.size() / 12, 0.);
      Json positions = Json::array();
      for (const auto& [volume, sensor] : sensors) {
        const auto center = sensor.surface->center(context->geometry);
        state.layerXmm.at(sensor.layer) += center.x() / 12.;
        positions.push_back({{"volume",volume},{"layer",sensor.layer},{"tile",sensor.tile},
                             {"transform",matrix(sensor.surface->localToGlobalTransform(context->geometry).matrix())},
                             {"center_mm",{center.x(),center.y(),center.z()}}});
      }
      versioned::replaceJson(directory / ("v"+std::to_string(context->version)+".surfaces.json"),
                             {{"snapshot_sha256",state.snapshotHash},{"positions",positions}});
    }
    if (batchSize) entry["run_id"] = runId;
    uint64_t window = 0;
    if (maxSetWindows) {
      if (!acquisition.is_open()) acquisition.open(acquisitionPath);
      window = clock.read(acquisition, meta, runId, *run);
      // Close before this child. Even an empty selection advances acquisition time.
      if (state.span.expired(window, maxSetWindows)) seal(context->version, state, true);
    }
#endif
    for (const auto& [id, transform] : (*snapshot)->correction)
      if (!sensors.at(id).surface->localToGlobalTransform(context->geometry).isApprox(transform))
        throw std::runtime_error("MOSAIX surface does not apply the assigned correction");
    for (const auto track : container) {
      Json report = {{"track", track.index()}};
      try {
        writeTrack(track, *measurements, *geometry, *context, metadata, report);
      } catch (const NonFiniteDerivative&) {
        // All equations are evaluated before opening a record. No partial write.
#ifdef TELESCOPE_MILLE_ZMQ
        if (auditFailures && batchSize && track.index() < podioIndices.size()) {
          ++state.rejected["nonFiniteDerivative"];
          ++derivativeFailures;
          entry["nonFiniteDerivative"].push_back(track.index());
          continue;
        }
#endif
        throw;
      }
#ifdef TELESCOPE_MILLE_ZMQ
      if (batchSize) {
        auto& current = state.current;
        const auto index = podioIndices.at(track.index());
        report["podio_track_index"] = index;
        report["batch_sequence"] = current.ordinal;
        report["batch_record"] = current.events.size();
        report["committed_unix_ns"] = nowNs();
        if (maxSetWindows) state.span.accept(window);
        current.events.push_back({{"run_number",metadata.runNumber},{"tf_id",entry["tf"]},
            {"event_number",entry["event"]},{"track_index",track.index()},{"podio_track_index",index},
            {"version",context->version},{"input_sequence",context->sequence},
            {"record",current.events.size()},{"committed_unix_ns",report["committed_unix_ns"]}});
        if (identity.value("max_outliers", 0u)) {
          current.events.back()["used_layers"] = report.at("used_layers");
          current.events.back()["excluded_layers"] = report.at("excluded_layers");
        }
        if (current.events.size() == batchSize) seal(context->version, state);
      }
#endif
      entry["tracks"].push_back(std::move(report));
    }
#ifdef TELESCOPE_MILLE_ZMQ
    if (batchSize) {
      if (state.count-before + derivativeFailures != podioIndices.size())
        throw std::runtime_error("MOSAIX selection count mismatch");
      monitor(context->version, state, false);
    }
#endif
    if (auto stats = mosaix::monitoring::RunStatistics::get(GetApplication()))
      stats->change(metadata.runNumber, [&](auto& counters) {
        counters.tracks += decisions->values.size();
        counters.records += entry["tracks"].size();
#ifdef TELESCOPE_MILLE_ZMQ
        if (maxSetWindows) counters.committed[context->version] = state.current.events.size();
        else
#endif
          counters.committed[context->version] += entry["tracks"].size();
      });
    journal << entry.dump() << '\n';
  }

  void Finish() override {
    for (auto& [version, batch] : batches) {
      if (batch.writer) batch.writer->finish();
#ifdef TELESCOPE_MILLE_ZMQ
      if (batchSize) {
        if (batch.current.writer) seal(version, batch);
        monitor(version, batch, true);
      }
#endif
    }
    journal.close();
  }
};
}
}

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  std::string path;
  bool diagnostics = false;
  app->SetDefaultParameter("MosaixMille:output", path, "New directory for versioned MOSAIX Mille files");
  app->SetDefaultParameter("MosaixMille:diagnostics", diagnostics, "Include native equations in events.jsonl");
  bool auditFailures = false;
  app->SetDefaultParameter("MosaixMille:auditDerivativeFailures", auditFailures,
                           "Diagnostic batches only: count and exclude non-finite derivative tracks");
  bool versioned = false;
  int size = 1000;
  uint64_t maxSetWindows = 0;
  std::string acquisition;
  app->SetDefaultParameter("MosaixMille:maxSetWindows", maxSetWindows, "Optional acquisition span in 50 us windows");
  app->SetDefaultParameter("MosaixMille:acquisitionLog", acquisition, "Builder acquisition origins in TF order");
  app->SetDefaultParameter("MosaixMille:versioned", versioned, "Seal batches while streaming");
  app->SetDefaultParameter("MosaixMille:acceptedTracksPerBatch", size, "Selected tracks per sealed file");
  if (size <= 0) throw std::runtime_error("Expected a positive MOSAIX batch size");
  app->Add(new eicrecon::telescope::MosaixMilleProcessor(path, diagnostics, versioned ? size : 0, auditFailures,
                                                      maxSetWindows, acquisition));
}
