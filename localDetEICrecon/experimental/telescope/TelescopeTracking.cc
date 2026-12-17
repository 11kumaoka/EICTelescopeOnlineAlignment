#include "factories/AlignedTrackerHits_factory.h"
// Experimental factory chain following EICrecon src/global/tracking/tracking.cc.
#include "factories/SyntheticTrackerHits_factory.h"
#include "factories/TelescopeSeed_factory.h"
#include "factories/tracking/TrackerMeasurementFromHits_factory.h"
#include "factories/tracking/CKFTracking_factory.h"
#include <factories/tracking/ActsToTracks_factory.h>
#include <factories/tracking/TrackerHitReconstruction_factory.h>
#include <factories/meta/CollectionCollector_factory.h>
#include <extensions/jana/JOmniFactoryGeneratorT.h>
#include <JANA/JApplication.h>
#include "FactoryAudit.h"
extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  using namespace eicrecon;
  app->Add(new eicrecon::telescope::FactoryAudit);
  bool channelInput=false;
  app->SetDefaultParameter("TelescopeTracking:channelInput",channelInput,
      "Decode immutable TelescopeChannels with the installed official TrackerHitReconstruction");
  bool eventAlignment=false;
  app->SetDefaultParameter("TelescopeTracking:eventAlignment",eventAlignment,
      "Apply the TelescopeStreaming input snapshot to the SVT channel hits");
  if(eventAlignment && !channelInput)
    throw std::invalid_argument("SVT event alignment requires channel input");
  if(channelInput) {
    app->Add(new JOmniFactoryGeneratorT<TrackerHitReconstruction_factory>(
        "TelescopeHitReconstruction", {"TelescopeChannels"},
        {eventAlignment ? "TelescopeNominalHits" : "TelescopeHits"}, app));
    if(eventAlignment) {
      app->Add(new JOmniFactoryGeneratorT<eicrecon::telescope::AlignedTrackerHits_factory>(
          "TelescopeAlignedHits", {"TelescopeNominalHits", "TelescopeAlignment"}, {"TelescopeHits"}, app));
    }
    app->Add(new JOmniFactoryGeneratorT<CollectionCollector_factory<edm4eic::MCRecoTrackerHitAssociation,true>>(
        "TelescopeHitAssociations", {}, {"TelescopeHitAssociations"}, app));
  } else {
    app->Add(new JOmniFactoryGeneratorT<eicrecon::telescope::SyntheticTrackerHits_factory>(
        "TelescopeSyntheticHits", {}, {"TelescopeHits", "TelescopeHitAssociations"}, app));
  }
  app->Add(new JOmniFactoryGeneratorT<eicrecon::telescope::TrackerMeasurementFromHits_factory>(
      "TelescopeMeasurements", {"TelescopeHits", "TelescopeAlignment"}, {"TelescopeMeasurements"}, app));
  app->Add(new JOmniFactoryGeneratorT<eicrecon::telescope::TelescopeSeed_factory>(
      "TelescopeSeeds", {"TelescopeHits"}, {"TelescopeSeeds", "TelescopeSeedParameters"}, app));
  app->Add(new JOmniFactoryGeneratorT<eicrecon::telescope::CKFTracking_factory>(
      "TelescopeCKF", {"TelescopeSeeds", "TelescopeMeasurements", "TelescopeAlignment"},
      {"TelescopeActsStates", "TelescopeActsTracks"}, {.electronHypothesis=true}, app));
  app->Add(new JOmniFactoryGeneratorT<ActsToTracks_factory>(
      "TelescopeTracks", {"TelescopeMeasurements", "TelescopeSeeds", "TelescopeActsStates",
       "TelescopeActsTracks", "TelescopeHitAssociations"},
      {"TelescopeTrajectories", "TelescopeTrackParameters", "TelescopeTracks",
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
       "TelescopeTrackLinks",
#endif
       "TelescopeTrackAssociations"}, app));
}
