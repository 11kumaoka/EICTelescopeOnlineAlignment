#include "TelescopeZmqEventSource.h"
#include "../alignment/AlignmentContextFactory.h"

#include <JANA/JFactoryGenerator.h>

#include <JANA/JApplication.h>
#include <JANA/JEventSourceGeneratorT.h>

#ifdef MOSAIX_STOP_TEST_ONLY
#include "StopTestBarrier.h"
#include <JANA/JEventProcessor.h>
namespace {
class StopChildProbe final : public JEventProcessor {
public:
  StopChildProbe() { SetLevel(JEventLevel::PhysicsEvent); }
  void Process(const std::shared_ptr<const JEvent>& event) override {
    stopTestBarrier("child", event->GetParentNumber(JEventLevel::Timeslice));
  }
};
}
#endif

extern "C" {
void InitPlugin(JApplication *application) {
  InitJANAPlugin(application);
#ifdef MOSAIX_STOP_TEST_ONLY
  application->Add(new StopChildProbe());
#endif
  // Parent-only jobs can request snapshots without loading the Unfolder.
  // JANA checks parameter names before the source's Open() callback.
  bool eventAlignment = false;
  application->SetDefaultParameter("MosaixSplitting:eventAlignment", eventAlignment,
                                   "Enable MOSAIX Timeslice alignment assignments at the input source");
  application->Add(new JFactoryGeneratorT<telescope::AlignmentContextFactory>());
  application->Add(new JEventSourceGeneratorT<TelescopeZmqEventSource>());
}
}
