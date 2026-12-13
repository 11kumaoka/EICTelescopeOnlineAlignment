#include "TelescopeZmqEventSource.h"
#include "../alignment/AlignmentContextFactory.h"

#include <JANA/JFactoryGenerator.h>

#include <JANA/JApplication.h>
#include <JANA/JEventSourceGeneratorT.h>

extern "C" {
void InitPlugin(JApplication *application) {
  InitJANAPlugin(application);
  application->Add(new JFactoryGeneratorT<telescope::AlignmentContextFactory>());
  application->Add(new JEventSourceGeneratorT<TelescopeZmqEventSource>());
}
}
