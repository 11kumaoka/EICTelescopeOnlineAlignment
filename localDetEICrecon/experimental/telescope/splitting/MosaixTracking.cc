// MOSAIX PhysicsEvent tracking using the existing telescope ACTS factories.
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
#include <mutex>

namespace {
class MosaixTrackAudit final : public JEventProcessor {
  std::ofstream m_output;
  std::mutex m_mutex;

  static nlohmann::json tracks(const JEvent& event, const std::string& statesTag,
                               const std::string& tracksTag) {
    const auto* states = event.GetSingle<Acts::ConstVectorMultiTrajectory>(statesTag);
    const auto* tracks = event.GetSingle<Acts::ConstVectorTrackContainer>(tracksTag);
    ActsExamples::ConstTrackContainer container(
        std::make_shared<Acts::ConstVectorTrackContainer>(*tracks),
        std::make_shared<Acts::ConstVectorMultiTrajectory>(*states));
    auto records = nlohmann::json::array();
    const Acts::ProxyAccessorBase<unsigned int, true> seedNumber("seed");
    for (const auto track : container) {
      auto residuals = nlohmann::json::array();
      for (const auto state : track.trackStatesReversed()) {
        if (!state.typeFlags().isMeasurement()) continue;
        if (!state.hasSmoothed() || !state.hasUncalibratedSourceLink() || state.calibratedSize() != 2)
          throw std::runtime_error("Incomplete MOSAIX ACTS measurement state");
        const auto link = state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>();
        // Biased local residual: the smoothed fit includes this measurement.
        const Acts::Vector2 residual = state.calibrated<2>() -
            state.projectorSubspaceHelper<2>().projector() * state.smoothed();
        residuals.push_back({{"measurement", link.index()},
                             {"surface", state.referenceSurface().geometryId().value()},
                             {"residualMM", {residual[0], residual[1]}}});
      }
      const auto p = track.parameters();
      records.push_back({{"measurements", track.nMeasurements()}, {"seed", seedNumber(track)},
                         {"outliers", track.nOutliers()}, {"chi2", track.chi2()},
                         {"boundParameters", {p[Acts::eBoundLoc0], p[Acts::eBoundLoc1],
                                              p[Acts::eBoundPhi], p[Acts::eBoundTheta],
                                              p[Acts::eBoundQOverP], p[Acts::eBoundTime]}},
                         {"states", std::move(residuals)}});
    }
    return records;
  }

public:
  explicit MosaixTrackAudit(const std::string& path) {
    SetLevel(JEventLevel::PhysicsEvent);
    m_output.exceptions(std::ios::badbit | std::ios::failbit);
    m_output.open(path, std::ios::out | std::ios::app);
  }

  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* frame = event->GetSingle<podio::Frame>();
    const auto metadata = nlohmann::json::parse(
        frame->getParameter<std::string>("MosaixPhysicsEvent").value());
    if (metadata.contains("alignmentVersion")) {
      const auto* context = event->GetSingle<telescope::EventAlignmentContext>("TelescopeAlignment");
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
    const nlohmann::json record = {
        {"tfID", metadata.at("tfID")}, {"eventID", metadata.at("eventID")},
        {"measurements", measurements->size()},
        {"tracks", tracks(*event, "MosaixActsStates", "MosaixActsTracks")},
        {"resolvedTracks", tracks(*event, "MosaixResolvedActsStates", "MosaixResolvedActsTracks")}};
    std::lock_guard lock(m_mutex);
    m_output << record.dump() << std::endl;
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
      {"MosaixActsStates", "MosaixActsTracks"}, {.electronHypothesis=true}, app));
  app->Add(new JOmniFactoryGeneratorT<eicrecon::AmbiguitySolver_factory>(
      "MosaixAmbiguitySolver", {"MosaixActsStates", "MosaixActsTracks"},
      {"MosaixResolvedActsStates", "MosaixResolvedActsTracks"},
      {.maximum_shared_hits=2, .n_measurements_min=4}, app));
  std::string auditPath;
  app->SetDefaultParameter("mosaix_tracking_audit:output", auditPath, "Optional ACTS tracking audit JSONL");
  if (!auditPath.empty()) app->Add(new MosaixTrackAudit(auditPath));
}
