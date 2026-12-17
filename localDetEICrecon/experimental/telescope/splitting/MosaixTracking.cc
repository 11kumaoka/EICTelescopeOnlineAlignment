// MOSAIX PhysicsEvent tracking using the existing telescope ACTS factories.
#include "../factories/tracking/CKFTracking_factory.h"
#include "../factories/tracking/TrackerMeasurementFromHits_factory.h"

#include <Acts/EventData/ProxyAccessor.hpp>
#include <JANA/JApplication.h>
#include <JANA/JEventProcessor.h>
#include <extensions/jana/JOmniFactoryGeneratorT.h>
#include <nlohmann/json.hpp>
#include <podio/Frame.h>
#include <fstream>
#include <mutex>

namespace {
class MosaixTrackAudit final : public JEventProcessor {
  std::ofstream m_output;
  std::mutex m_mutex;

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
    const auto* measurements = event->GetCollection<edm4eic::Measurement2D>("MosaixMeasurements");
    const auto* hits = event->GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
    const auto* states = event->GetSingle<Acts::ConstVectorMultiTrajectory>("MosaixActsStates");
    const auto* tracks = event->GetSingle<Acts::ConstVectorTrackContainer>("MosaixActsTracks");
    ActsExamples::ConstTrackContainer container(
        std::make_shared<Acts::ConstVectorTrackContainer>(*tracks),
        std::make_shared<Acts::ConstVectorMultiTrajectory>(*states));
    if (measurements->size() != hits->size())
      throw std::runtime_error("MOSAIX ACTS measurement conversion lost a hit");
    auto accepted = nlohmann::json::array();
    const Acts::ProxyAccessorBase<unsigned int, true> seedNumber("seed");
    for (const auto track : container) {
      accepted.push_back({{"measurements", track.nMeasurements()}, {"seed", seedNumber(track)},
                          {"outliers", track.nOutliers()}, {"chi2", track.chi2()}});
    }
    const nlohmann::json record = {
        {"tfID", metadata.at("tfID")}, {"eventID", metadata.at("eventID")},
        {"measurements", measurements->size()}, {"tracks", std::move(accepted)}};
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
  std::string auditPath;
  app->SetDefaultParameter("mosaix_tracking_audit:output", auditPath, "Optional ACTS tracking audit JSONL");
  if (!auditPath.empty()) app->Add(new MosaixTrackAudit(auditPath));
}
