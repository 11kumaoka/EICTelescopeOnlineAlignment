// MOSAIX PhysicsEvent tracking using the existing telescope ACTS factories.
#include "MosaixActsToTracks_factory.h"
#include "MosaixAlignmentTrackSelection_factory.h"
#include "../factories/tracking/CKFTracking_factory.h"
#include "../factories/tracking/TrackerMeasurementFromHits_factory.h"

#include <Acts/EventData/ProxyAccessor.hpp>
#include <ActsExamples/EventData/IndexSourceLink.hpp>
#include <JANA/JApplication.h>
#include <JANA/JEventProcessor.h>
#include <extensions/jana/JOmniFactoryGeneratorT.h>
#include <factories/tracking/AmbiguitySolver_factory.h>
#include <nlohmann/json.hpp>
#include <podio/Frame.h>
#include <fstream>
#ifdef MOSAIX_RUN93_FULL_SEARCH
#include "MosaixAttemptLog.h"
#include <map>
#include <optional>
#endif
#include <mutex>

namespace eicrecon::telescope {
NLOHMANN_JSON_SERIALIZE_ENUM(AlignmentDecision, {
    {AlignmentDecision::Accepted, "accepted"},
    {AlignmentDecision::MeasurementCount, "measurementCount"},
    {AlignmentDecision::DuplicateLayer, "duplicateLayer"},
    {AlignmentDecision::MissingEndpoint, "missingEndpoint"},
    {AlignmentDecision::Outlier, "outlier"},
    {AlignmentDecision::InvalidState, "invalidState"},
    {AlignmentDecision::NonFiniteDerivative, "nonFiniteDerivative"},
})
}

namespace {
class MosaixTrackAudit final : public JEventProcessor {
  std::ofstream m_output;
  std::mutex m_mutex;
  const std::string m_mode;
#ifdef MOSAIX_RUN93_FULL_SEARCH
  using AttemptLog = eicrecon::telescope::MosaixAttemptLog;
  AttemptLog m_attemptLog;
#endif

  static nlohmann::json tracks(const JEvent& event, const std::string& statesTag,
                               const std::string& tracksTag, const Acts::GeometryContext& geometry) {
    const auto* measurements = event.GetCollection<edm4eic::Measurement2D>("MosaixMeasurements");
    const auto* hits = event.GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
    const auto* states = event.GetSingle<Acts::ConstVectorMultiTrajectory>(statesTag);
    const auto* tracks = event.GetSingle<Acts::ConstVectorTrackContainer>(tracksTag);
    ActsExamples::ConstTrackContainer container(
        std::make_shared<Acts::ConstVectorTrackContainer>(*tracks),
        std::make_shared<Acts::ConstVectorMultiTrajectory>(*states));
    auto records = nlohmann::json::array();
    const Acts::ProxyAccessorBase<unsigned int, true> seedNumber("seed");
#ifdef MOSAIX_RUN93_FULL_SEARCH
    const Acts::ProxyAccessorBase<unsigned int, true> backwardFlag("mosaixBackward");
    const Acts::ProxyAccessorBase<unsigned int, true> tileRetryFlag("mosaixTileRetry");
#endif
    for (const auto track : container) {
      auto indices = nlohmann::json::array();
      auto measurementChi2 = nlohmann::json::array();
      auto outlierIndices = nlohmann::json::array();
      auto outlierChi2 = nlohmann::json::array();
      auto residuals = nlohmann::json::array();
      for (const auto state : track.trackStatesReversed()) {
        if (state.typeFlags().isOutlier()) {
          if (state.hasUncalibratedSourceLink()) {
            const auto link = state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>();
            const auto m = measurements->at(link.index());
            if (m.getHits().size() != 1)
              throw std::runtime_error("Ambiguous MOSAIX outlier measurement");
            const auto id = m.getHits()[0].getObjectID();
            if (id.index < 0 || hits->at(id.index).getObjectID() != id)
              throw std::runtime_error("Invalid MOSAIX outlier hit");
            outlierIndices.push_back(id.index);
            outlierChi2.push_back(state.chi2());
          }
          continue;
        }
        if (!state.typeFlags().isMeasurement()) continue;
        if (!state.hasSmoothed() || !state.hasUncalibratedSourceLink() || state.calibratedSize() != 2)
          throw std::runtime_error("Incomplete MOSAIX ACTS measurement state");
        const auto link = state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>();
        const auto measurement = measurements->at(link.index());
        if (measurement.getHits().size() != 1)
          throw std::runtime_error("Ambiguous MOSAIX measurement");
        const auto id = measurement.getHits()[0].getObjectID();
        if (id.index < 0 || hits->at(id.index).getObjectID() != id)
          throw std::runtime_error("Invalid MOSAIX track hit");
        indices.push_back(id.index);
        measurementChi2.push_back(state.chi2());
        // Biased local residual: the smoothed fit includes this measurement.
        const Acts::Vector2 residual = state.calibrated<2>() -
            state.projectorSubspaceHelper<2>().projector() * state.smoothed();
        residuals.push_back({{"measurement", link.index()},
                             {"surface", state.referenceSurface().geometryId().value()},
                             {"residualMM", {residual[0], residual[1]}}});
      }
      const auto reference = track.createParametersAtReference();
      const auto position = reference.position(geometry);
      const auto v = reference.momentum();
      const auto p = track.parameters();
      records.push_back({{"measurements", track.nMeasurements()}, {"seed", seedNumber(track)},
                         {"hitIndices", indices}, {"ndf", track.nDoF()},
                         {"measurementChi2", measurementChi2},
                         {"positionMM", {position.x(), position.y(), position.z()}},
                         {"momentumGeV", {v.x(), v.y(), v.z()}},
                         {"outliers", track.nOutliers()}, {"chi2", track.chi2()},
                         {"outlierIndices", outlierIndices}, {"outlierChi2", outlierChi2},
                         {"boundParameters", {p[Acts::eBoundLoc0], p[Acts::eBoundLoc1],
                                              p[Acts::eBoundPhi], p[Acts::eBoundTheta],
                                              p[Acts::eBoundQOverP], p[Acts::eBoundTime]}},
                         {"states", std::move(residuals)}});
#ifdef MOSAIX_RUN93_FULL_SEARCH
      records.back()["trackingDirection"] = backwardFlag(track) ? "backward" : "forward";
      if (tileRetryFlag(track)) records.back()["tileRetry"] = true;
#endif
    }
    return records;
  }

public:
  MosaixTrackAudit(const std::string& path, const std::string& mode) : m_mode(mode) {
    SetLevel(JEventLevel::PhysicsEvent);
    m_output.exceptions(std::ios::badbit | std::ios::failbit);
    m_output.open(path, std::ios::out | std::ios::app);
#ifdef MOSAIX_RUN93_FULL_SEARCH
    if (m_mode == "sidecar") m_attemptLog.open(path);
#endif
  }

  void Finish() override {
    m_output.close();
#ifdef MOSAIX_RUN93_FULL_SEARCH
    m_attemptLog.close();
#endif
  }

  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* frame = event->GetSingle<podio::Frame>();
    const auto metadata = nlohmann::json::parse(
        frame->getParameter<std::string>("MosaixPhysicsEvent").value());
    auto geometry = Acts::GeometryContext::dangerouslyDefaultConstruct();
    if (metadata.contains("alignmentVersion")) {
      const auto* context = event->GetSingle<telescope::EventAlignmentContext>("TelescopeAlignment");
      geometry = context->geometry;
      const auto* snapshot =
          context->geometry.maybeGet<telescope::GeometryAlignmentService::SnapshotPtr>();
      const auto& parent = event->GetParent(JEventLevel::Timeslice);
      const auto* assignment = parent.GetSingle<telescope::GeometryAlignmentService::Assignment>(
          telescope::kMosaixAlignmentAssignment);
      if (!assignment || assignment->sequence != context->sequence ||
          !snapshot || !*snapshot || *snapshot != assignment->snapshot ||
          (*snapshot)->version != context->version ||
          metadata.at("alignmentVersion") != context->version ||
          metadata.at("inputSequence") != context->sequence)
        throw std::runtime_error("MOSAIX tracking did not receive the parent alignment context");
    }
    const auto* measurements = event->GetCollection<edm4eic::Measurement2D>("MosaixMeasurements");
    const auto* hits = event->GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
    if (measurements->size() != hits->size())
      throw std::runtime_error("MOSAIX ACTS measurement conversion lost a hit");
    const auto* decisions = event->GetSingle<eicrecon::telescope::MosaixAlignmentDecisions>(
        "MosaixAlignmentDecisions");
    nlohmann::json record = {
        {"alignmentDecisions", decisions->values},
        {"alignmentTracks", tracks(*event, "MosaixAlignmentActsStates", "MosaixAlignmentActsTracks", geometry)},
        {"tfID", metadata.at("tfID")}, {"eventID", metadata.at("eventID")},
        {"measurements", measurements->size()},
        {"tracks", tracks(*event, "MosaixActsStates", "MosaixActsTracks", geometry)},
        {"resolvedTracks", tracks(*event, "MosaixResolvedActsStates", "MosaixResolvedActsTracks", geometry)}};
#ifdef MOSAIX_RUN93_FULL_SEARCH
    const auto* diagnostics = event->GetSingle<eicrecon::telescope::MosaixCkfDiagnostics>(
        "MosaixCkfDiagnostics");
    std::optional<AttemptLog::Frame> frameBytes;
    auto attempts = nlohmann::json::array();
    std::map<std::string, std::size_t> statusCounts;
    const auto addSurface = [](nlohmann::json& item, const auto& visit) {
      item["traversal"] = visit.traversal;
      if (!visit.surfaceId.empty()) item["surfaceId"] = visit.surfaceId;
      if (visit.predictedLocalMM) item["predictedLocalMM"] = *visit.predictedLocalMM;
      if (visit.insideBounds.has_value()) item["insideBounds"] = *visit.insideBounds;
    };
    for (const auto& a : diagnostics->attempts) {
      if (m_mode == "sidecar") ++statusCounts[a.status];
      auto states = nlohmann::json::array();
      for (const auto& state : a.states) {
        nlohmann::json item{{"measurement",state.measurement},{"outlier",state.outlier},
                            {"chi2",state.chi2}};
        const auto measurement = measurements->at(state.measurement);
        if (measurement.getHits().size()!=1)
          throw std::runtime_error("Ambiguous MOSAIX diagnostic measurement");
        const auto id = measurement.getHits()[0].getObjectID();
        if (id.index<0 || hits->at(id.index).getObjectID()!=id)
          throw std::runtime_error("Invalid MOSAIX diagnostic hit");
        item["cluster"] = id.index;
        addSurface(item, state);
        if (state.residualMM) item["residualMM"] = *state.residualMM;
        if (state.sigmaMM) item["sigmaMM"] = *state.sigmaMM;
        if (state.innovationCovarianceMM2)
          item["innovationCovarianceMM2"] = *state.innovationCovarianceMM2;
        states.push_back(std::move(item));
      }
      auto nonSourceStates = nlohmann::json::array();
      for (const auto& visit : a.nonSourceStates) {
        nlohmann::json item{{"hole",visit.hole}};
        addSurface(item, visit);
        nonSourceStates.push_back(std::move(item));
      }
      nlohmann::json branch{{"seed",a.seed},{"direction",a.backward ? "backward" : "forward"},
                            {"status",a.status},{"measurements",a.measurements},
                            {"outliers",a.outliers},{"states",std::move(states)},
                            {"nonSourceStates",std::move(nonSourceStates)}};
      if (!a.error.empty()) branch["error"] = a.error;
      if (a.tileRetry) branch["tileRetry"] = true;
      attempts.push_back(std::move(branch));
    }
    auto& details = record["trackingDiagnostics"];
    details = {{"seedCount", diagnostics->seedCount}, {"tileRetrySeeds", diagnostics->tileRetrySeeds}};
    if (m_mode == "sidecar") {
      nlohmann::json payload = {{"tfID", record.at("tfID")}, {"eventID", record.at("eventID")}};
      payload["attempts"] = std::move(attempts);
      const auto raw = payload.dump();
      if (raw.size() <= AttemptLog::maxSize) {
        frameBytes = AttemptLog::compress(raw);
        details["attemptStatusCounts"] = statusCounts;
      } else {
        // Never truncate diagnostics or abort acquisition on a very large event.
        details["inlineOverflow"] = true;
        details["attempts"] = std::move(payload["attempts"]);
      }
    } else if (m_mode == "inline") {
      details["attempts"] = std::move(attempts);
    }
#endif
    for (const auto& failure : decisions->derivativeFailures) {
      record["derivativeFailures"].push_back({
          {"resolvedIndex", failure.resolvedIndex}, {"layer", failure.layer},
          {"matrix", failure.matrix}, {"row", failure.row}, {"column", failure.column},
          {"kind", failure.kind}});
    }
#ifdef MOSAIX_RUN93_FULL_SEARCH
    if (frameBytes) {
      std::lock_guard lock(m_mutex);
      const auto offset = m_attemptLog.append(*frameBytes);
      details["attemptsRef"] = {{"offset", offset}, {"size", frameBytes->bytes.size()},
                                {"rawSize", frameBytes->rawSize}};
      m_output << record.dump() << std::endl;
      return;
    }
#endif
    const auto line = record.dump();
    std::lock_guard lock(m_mutex);
    m_output << line << std::endl;
  }
};
}

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  using eicrecon::telescope::CKFTracking_factory;
  using eicrecon::telescope::TrackerMeasurementFromHits_factory;

  app->Add(new JOmniFactoryGeneratorT<TrackerMeasurementFromHits_factory>(
      "MosaixMeasurements", {"MosaixRecHits", "TelescopeAlignment"}, {"MosaixMeasurements"}, app));
  app->Add(new JOmniFactoryGeneratorT<CKFTracking_factory>(
      "MosaixCKF", {"MosaixSeeds", "MosaixMeasurements", "TelescopeAlignment"},
      {"MosaixActsStates", "MosaixActsTracks",
#ifdef MOSAIX_RUN93_FULL_SEARCH
       "MosaixCkfDiagnostics",
#endif
      }, {.electronHypothesis=true}, app));
  app->Add(new JOmniFactoryGeneratorT<eicrecon::AmbiguitySolver_factory>(
      "MosaixAmbiguitySolver", {"MosaixActsStates", "MosaixActsTracks"},
      {"MosaixResolvedActsStates", "MosaixResolvedActsTracks"},
      {.maximum_shared_hits=2, .n_measurements_min=4}, app));
  // Persist all resolved tracks independently of the Mille selection.
  app->Add(new JOmniFactoryGeneratorT<eicrecon::telescope::MosaixActsToTracks_factory>(
      "MosaixActsToTracks", {"MosaixMeasurements", "MosaixSeeds", "MosaixResolvedActsStates",
                             "MosaixResolvedActsTracks", "TelescopeAlignment"},
      {"MosaixTrajectories", "MosaixTrackParameters", "MosaixTracks",
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
       "MosaixTrackLinks",
#endif
      }, app));
  app->Add(new JOmniFactoryGeneratorT<eicrecon::telescope::MosaixAlignmentTrackSelection_factory>(
      "MosaixAlignmentTrackSelection",
      {"MosaixResolvedActsTracks", "MosaixResolvedActsStates", "MosaixMeasurements", "MosaixCandidatePaths",
#ifdef MOSAIX_RUN93_FULL_SEARCH
       "TelescopeAlignment",
#endif
      },
      {"MosaixAlignmentActsTracks", "MosaixAlignmentActsStates", "MosaixAlignmentDecisions"}, app));
  std::string auditPath;
  app->SetDefaultParameter("mosaix_tracking_audit:output", auditPath, "Optional ACTS tracking audit JSONL");
  std::string mode = "inline";
  app->SetDefaultParameter("mosaix_tracking_audit:diagnostics", mode,
                           "CKF attempts in tracking journal: inline, sidecar or summary");
  if (mode != "inline" && mode != "sidecar" && mode != "summary")
    throw std::invalid_argument("Invalid MOSAIX tracking audit diagnostics mode");
  if (!auditPath.empty()) app->Add(new MosaixTrackAudit(auditPath, mode));
}
