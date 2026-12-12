// Register the installed EICrecon digitizer for the shared MOSAIX readout.
#include <JANA/JApplication.h>
#include <edm4eic/EDM4eicVersion.h>
#include <extensions/jana/JOmniFactoryGeneratorT.h>
#include <factories/digi/SiliconTrackerDigi_factory.h>

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  using namespace eicrecon;
  // Transport verification uses no additional threshold or time smearing.
  app->Add(new JOmniFactoryGeneratorT<SiliconTrackerDigi_factory>(
      "MosaixRawHits", {"EventHeader", "MosaixHits"},
      {"MosaixRawHits",
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
       "MosaixRawHitLinks",
#endif
       "MosaixRawHitAssociations"},
      {.threshold = 0., .timeResolution = 0.}, app));
}
