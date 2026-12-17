#include "TelescopeZmqEventSource.h"
#include "../alignment/AlignmentContextFactory.h"

#include <JANA/JFactoryGenerator.h>

#include <JANA/JApplication.h>
#include <JANA/JEventSourceGeneratorT.h>

extern "C" {
void InitPlugin(JApplication *application) {
  InitJANAPlugin(application);
  // Parent-only jobs can request snapshots without loading the Unfolder.
  // JANA checks parameter names before the source's Open() callback.
  bool eventAlignment = false;
  application->SetDefaultParameter("MosaixSplitting:eventAlignment", eventAlignment,
                                   "Enable MOSAIX Timeslice alignment assignments at the input source");
  application->Add(new JFactoryGeneratorT<telescope::AlignmentContextFactory>());
  application->Add(new JEventSourceGeneratorT<TelescopeZmqEventSource>());
}
}
