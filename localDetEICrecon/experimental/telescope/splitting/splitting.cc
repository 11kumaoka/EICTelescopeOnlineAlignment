// MOSAIX-specific plugin; separate from the existing SVT tracking plugin.
#include "TimeframeSplitter.h"
#include "MosaixSeed_factory.h"
#include <JANA/JApplication.h>
#include <JANA/JFactoryGenerator.h>
#include <algorithms/tracking/TrackerHitReconstruction.h>
#include <extensions/jana/JOmniFactory.h>
#include <extensions/jana/JOmniFactoryGeneratorT.h>
#include <services/algorithms_init/AlgorithmsInit_service.h>
#include <services/geometry/dd4hep/DD4hep_service.h>
#include <memory>
#include <mutex>

namespace {
using Algorithm = eicrecon::TrackerHitReconstruction;
class MosaixHitReconstructionFactory
    : public JOmniFactory<MosaixHitReconstructionFactory, eicrecon::TrackerHitReconstructionConfig> {
  PodioInput<edm4eic::RawTrackerHit> m_rawTrackerHits_inCol{this};
  PodioOutput<edm4eic::TrackerHit> m_trackerHits_outCol{this};
  Service<DD4hep_service> m_geoSvc{this};
  Service<AlgorithmsInit_service> m_algorithmsInit{this};
  std::unique_ptr<Algorithm> m_algorithm;
  inline static std::mutex s_geometryMutex;

public:
  void Configure() {
    std::lock_guard lock(s_geometryMutex);
    m_algorithm = std::make_unique<Algorithm>(GetPrefix());
    m_algorithm->level(static_cast<algorithms::LogLevel>(logger()->level()));
    m_algorithm->applyConfig(config());
    m_algorithm->init();
  }

  void Process(int32_t, uint64_t) {
    // The pinned DD4hep converter uses the shared TGeo navigator during
    // position lookup. Concurrent Timeslices must keep that lookup intact.
    std::lock_guard lock(s_geometryMutex);
    m_algorithm->process({m_rawTrackerHits_inCol()}, {m_trackerHits_outCol().get()});
  }
};

// The pinned EICrecon generator defaults to PhysicsEvent. Set the level
// before PreInit wires the factory's input and output collections.
class MosaixHitReconstructionGenerator final : public JFactoryGenerator {
public:
  explicit MosaixHitReconstructionGenerator(JApplication* app) : m_app(app) {}

  void GenerateFactories(JFactorySet* factorySet) override {
    using Factory = MosaixHitReconstructionFactory;
    auto factory = std::make_unique<Factory>();
    factory->SetApplication(m_app);
    factory->SetPluginName(GetPluginName());
    factory->SetFactoryName(JTypeInfo::demangle<Factory>());
    factory->SetLevel(JEventLevel::Timeslice);
    factory->config().timeResolution = 50000.f;
    factory->PreInit("MosaixHitReconstruction", {"MosaixRawHits"}, {"MosaixRecHits"});
    factorySet->Add(factory.release());
  }

private:
  JApplication* m_app;
};
}

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  bool splitTimeframes=true;
  app->SetDefaultParameter("mosaix_split_timeframes",splitTimeframes,
                           "Enable MOSAIX timeslice to physics event splitting");
  if(!splitTimeframes) return;

  // RecHit is made at the parent Timeslice level, like EICrecon's detectors.
  app->Add(new MosaixHitReconstructionGenerator(app));

  // Same wiring as JOmniUnfolderGeneratorT in the user's EICrecon
  // splitting.cc, without requiring that newer helper header in the image.
  auto* splitter=new eicrecon::telescope::splitting::TimeframeSplitter;
  splitter->SetPrefix("MosaixTimeframeSplitter");
  splitter->WireInputs(JEventLevel::Timeslice, {},
                       {"EventHeader","MosaixRawHits","MosaixRecHits"},{},{});
  splitter->WireOutputs(JEventLevel::PhysicsEvent,
                        {"EventHeader","MosaixRawHits","MosaixRecHits"},{},false);
  app->Add(splitter);

  bool seedTracks = false;
  app->SetDefaultParameter("mosaix_seed_tracks", seedTracks,
                           "Produce straight-line MOSAIX seeds on the PhysicsEvent children");
  if (seedTracks) {
    using eicrecon::telescope::splitting::MosaixSeed_factory;
    app->Add(new JOmniFactoryGeneratorT<MosaixSeed_factory>(
        "MosaixSeeds", {"MosaixRecHits", "MosaixCandidatePaths"},
        {"MosaixSeeds", "MosaixSeedParameters"}, app));
  }
}
