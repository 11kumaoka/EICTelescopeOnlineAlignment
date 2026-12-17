// MOSAIX-specific plugin; separate from the existing SVT tracking plugin.
#include "TimeframeSplitter.h"
#include <JANA/JApplication.h>
#include <extensions/jana/JOmniFactoryGeneratorT.h>
#include <factories/tracking/TrackerHitReconstruction_factory.h>

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  bool splitTimeframes=true;
  app->SetDefaultParameter("mosaix_split_timeframes",splitTimeframes,
                           "Enable MOSAIX timeslice to physics event splitting");
  if(!splitTimeframes) return;

  // RecHit is made at the parent Timeslice level, like EICrecon's detectors.
  app->Add(new JOmniFactoryGeneratorT<eicrecon::TrackerHitReconstruction_factory>(
      "MosaixHitReconstruction",{"MosaixRawHits"},{"MosaixRecHits"},
      {.timeResolution=50000.f},app,JEventLevel::Timeslice));

  // Same wiring as JOmniUnfolderGeneratorT in the user's EICrecon
  // splitting.cc, without requiring that newer helper header in the image.
  auto* splitter=new eicrecon::telescope::splitting::TimeframeSplitter;
  splitter->SetPrefix("MosaixTimeframeSplitter");
  splitter->WireInputs(JEventLevel::Timeslice, {},
                       {"EventHeader","MosaixRawHits","MosaixRecHits"},{},{});
  splitter->WireOutputs(JEventLevel::PhysicsEvent,
                        {"EventHeader","MosaixRawHits","MosaixRecHits"},{},false);
  app->Add(splitter);
}
