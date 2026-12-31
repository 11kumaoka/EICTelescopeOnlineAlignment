// MOSAIX-specific plugin; separate from the existing SVT tracking plugin.
#include "TimeframeSplitter.h"
#include "../MosaixLayout.h"
#include "MosaixTimeframeSelectionFactory.h"
#include "MosaixSeed_factory.h"
#include "../alignment/AlignmentContextFactory.h"
#include <JANA/JApplication.h>
#include <JANA/JFactoryGenerator.h>
#include "MosaixHitReconstruction.h"
#include "MosaixPixelMask.h"
#include <algorithms/tracking/ActsGeometryProvider.h>
#include <DD4hep/VolumeManager.h>
#include <Evaluator/DD4hepUnits.h>
#include <extensions/jana/JOmniFactory.h>
#include <extensions/jana/JOmniFactoryGeneratorT.h>
#include <services/algorithms_init/AlgorithmsInit_service.h>
#include <services/geometry/acts/ACTSGeo_service.h>
#include <services/geometry/dd4hep/DD4hep_service.h>
#include <memory>
#include <mutex>

namespace {
namespace mosaix = eicrecon::telescope::splitting;
using Algorithm = mosaix::MosaixHitReconstruction;
using AlignmentAssignment = telescope::GeometryAlignmentService::Assignment;
class MosaixHitReconstructionFactory
    : public JOmniFactory<MosaixHitReconstructionFactory, mosaix::MosaixHitReconstructionConfig> {
  PodioInput<edm4eic::RawTrackerHit> m_rawTrackerHits_inCol{this};
  PodioOutput<edm4eic::TrackerHit> m_trackerHits_outCol{this};
  // MOSAIX extension: consume exact readout windows and publish all members
  // from this factory so no downstream clustering stage is needed.
  // Keep the untagged input in the middle. JANA drops trailing empty tags.
  Input<Algorithm::Info, true> m_timeframe{this};
  Input<mosaix::MosaixTimeframeSelection> m_selection{this};
  Input<AlignmentAssignment, true> m_alignment{this};
  Output<mosaix::MosaixClusterLinks> m_links{this};
  Output<mosaix::MosaixMaskedHits> m_masked{this};
  std::shared_ptr<const mosaix::MosaixPixelMask> m_mask;
  unsigned m_layerCount = mosaix_layers::legacyCount;
  Service<DD4hep_service> m_geoSvc{this};
  Service<AlgorithmsInit_service> m_algorithmsInit{this};
  std::unique_ptr<Algorithm> m_algorithm;
  inline static std::mutex s_geometryMutex;

public:
  explicit MosaixHitReconstructionFactory(std::shared_ptr<const mosaix::MosaixPixelMask> mask)
      : m_mask(std::move(mask)) {}

  void Configure() {
    std::lock_guard lock(s_geometryMutex);
    m_layerCount = mosaix_layers::configured(GetApplication()->GetJParameterManager());
    m_algorithm = std::make_unique<Algorithm>(GetPrefix());
    m_algorithm->level(static_cast<algorithms::LogLevel>(logger()->level()));
    m_algorithm->applyConfig(config());
    m_algorithm->init();
  }

  void reconstruct(edm4eic::TrackerHitCollection* output) {
    const auto* raw = m_rawTrackerHits_inCol();
    std::unique_ptr<edm4eic::RawTrackerHitCollection> subset;
    if (!m_mask->empty()) {
      auto masked = std::make_unique<mosaix::MosaixMaskedHits>();
      subset = std::make_unique<edm4eic::RawTrackerHitCollection>();
      subset->setSubsetCollection();
      for (std::size_t i = 0; i < raw->size(); ++i) {
        const auto hit = raw->at(i);
        if (m_mask->contains(hit.getCellID())) masked->indices.push_back(i);
        else subset->push_back(hit);
      }
      raw = subset.get();
      m_masked().push_back(masked.release());
    }
    if (!config().enableClustering) {
      m_algorithm->TrackerHitReconstruction::process({raw}, {output});
      return;
    }
    if (m_timeframe().size() != 1) throw std::runtime_error("Expected MOSAIX window metadata");
    auto links = std::make_unique<mosaix::MosaixClusterLinks>();
    m_algorithm->process({raw}, {output}, *m_timeframe().front(), *links);
    m_links().push_back(links.release());
  }

  void Process(int32_t, uint64_t) {
    if (m_selection().size() != 1) throw std::runtime_error("Expected one MOSAIX TF selection");
    if (!m_timeframe().empty() && (m_timeframe().front()->activeLayerMask >> m_layerCount))
      throw std::runtime_error("MXTF active layer outside the MOSAIX geometry");
    if (!m_selection().front()->accepted) {
      // JOmniFactory publishes the empty RecHit collection for this parent.
      if (config().enableClustering) m_links().push_back(new mosaix::MosaixClusterLinks);
      return;
    }
    // The pinned DD4hep converter uses the shared TGeo navigator during
    // position lookup. Concurrent Timeslices must keep that lookup intact.
    std::lock_guard lock(s_geometryMutex);
    if (m_alignment().empty()) {
      reconstruct(m_trackerHits_outCol().get());
      return;
    }
    if (m_alignment().size() != 1) throw std::runtime_error("Expected one MOSAIX alignment assignment");
    const auto& assignment = *m_alignment().front();
    const auto alignedContext = telescope::alignmentContext(assignment);
    const auto provider = GetApplication()->GetService<ACTSGeo_service>()->actsGeoProvider();
    const auto& nominalContext = provider->getActsGeometryContext();
    const auto converter = algorithms::GeoSvc::instance().cellIDPositionConverter();
    edm4eic::TrackerHitCollection nominal;
    reconstruct(&nominal);
    for (size_t index = 0; index < nominal.size(); ++index) {
      const auto hit = nominal.at(index);
      const auto* volume = converter->findContext(hit.getCellID());
      if (!volume) throw std::runtime_error("MOSAIX hit has no DD4hep volume");
      auto output = hit.clone();
      if (assignment.snapshot->correction.contains(volume->identifier)) {
        const auto* surface = provider->surfaceMap().at(volume->identifier);
        // Preserve DD4hep precision until the final EDM float conversion.
        Acts::Vector3 point;
        if (config().enableClustering) {
          // The representative CellID identifies the surface, not the centroid.
          const auto& center = m_links().at(0)->centroidsMM.at(index);
          point = Acts::Vector3(center[0], center[1], center[2]);
        } else {
          const auto p = converter->position(hit.getCellID());
          point = Acts::Vector3(p.x()/dd4hep::mm, p.y()/dd4hep::mm, p.z()/dd4hep::mm);
        }
        const Acts::Vector3 aligned = surface->localToGlobalTransform(alignedContext) *
                                     (surface->localToGlobalTransform(nominalContext).inverse() * point);
        output.setPosition({static_cast<float>(aligned.x()), static_cast<float>(aligned.y()),
                            static_cast<float>(aligned.z())});
      }
      m_trackerHits_outCol()->push_back(output);
    }
  }
};

// The pinned EICrecon generator defaults to PhysicsEvent. Set the level
// before PreInit wires the factory's input and output collections.
class MosaixHitReconstructionGenerator final : public JFactoryGenerator {
public:
  explicit MosaixHitReconstructionGenerator(JApplication* app) : m_app(app) {
    std::string path;
    app->SetDefaultParameter("MosaixSplitting:MosaixHitReconstruction:pixel_mask_file", path,
                             "JSON array of masked MOSAIX pixel addresses");
    const auto layers = mosaix_layers::configured(app->GetJParameterManager());
    m_mask = std::make_shared<const mosaix::MosaixPixelMask>(mosaix::loadPixelMask(path, layers));
  }

  void GenerateFactories(JFactorySet* factorySet) override {
    using Factory = MosaixHitReconstructionFactory;
    auto factory = std::make_unique<Factory>(m_mask);
    factory->SetApplication(m_app);
    factory->SetPluginName(GetPluginName());
    factory->SetFactoryName(JTypeInfo::demangle<Factory>());
    factory->SetLevel(JEventLevel::Timeslice);
    factory->config().timeResolution = 50000.f;
    factory->PreInit("MosaixHitReconstruction",
                     {"MosaixRawHits", "", mosaix::selectionTag, telescope::kMosaixAlignmentAssignment},
                     {"MosaixRecHits", mosaix::clusterTag, mosaix::maskedTag});
    // Register both before JANA checks for unused parameters. Factory Init runs later.
    m_app->SetDefaultParameter(factory->GetPrefix() + ":timeResolution",
        factory->config().timeResolution, "MOSAIX integration window width in ns");
    m_app->SetDefaultParameter(factory->GetPrefix() + ":enableClustering",
        factory->config().enableClustering,
        "Merge eight-connected pixels in the same MOSAIX sensor and window");
    factorySet->Add(factory.release());
  }

private:
  JApplication* m_app;
  std::shared_ptr<const mosaix::MosaixPixelMask> m_mask;
};
}

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  bool splitTimeframes=true;
  app->SetDefaultParameter("mosaix_split_timeframes",splitTimeframes,
                           "Enable MOSAIX timeslice to physics event splitting");
  bool reconstructOnly = false;
  app->SetDefaultParameter("MosaixSplitting:reconstructOnly", reconstructOnly,
                           "Register parent hit reconstruction without unfolding PhysicsEvents");
  if (!reconstructOnly && !splitTimeframes) return;
  unsigned layers = mosaix_layers::legacyCount;
  app->SetDefaultParameter(mosaix_layers::parameter, layers, "Number of physical MOSAIX sensitive layers");
  mosaix_layers::checkedCount(layers);
  mosaix::MosaixTimeframeSelectionFactory::install(app);
  if (reconstructOnly) {
    app->Add(new MosaixHitReconstructionGenerator(app));
    return;
  }

  bool eventAlignment = false;
  app->SetDefaultParameter("MosaixSplitting:eventAlignment", eventAlignment,
                           "Enable MOSAIX Timeslice alignment assignments at the input source");
  std::string alignmentConfig;
  app->SetDefaultParameter("MosaixSplitting:alignmentConfig", alignmentConfig,
                           "MOSAIX configuration file hashed into the live alignment identity");

  // RecHit is made at the parent Timeslice level, like EICrecon's detectors.
  app->Add(new MosaixHitReconstructionGenerator(app));

  // Same wiring as JOmniUnfolderGeneratorT in the user's EICrecon
  // splitting.cc, without requiring that newer helper header in the image.
  auto* splitter=new eicrecon::telescope::splitting::TimeframeSplitter;
  splitter->config().nLayers = layers;
  if (layers == 4) splitter->config().minCoincidentLayers = 4;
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
