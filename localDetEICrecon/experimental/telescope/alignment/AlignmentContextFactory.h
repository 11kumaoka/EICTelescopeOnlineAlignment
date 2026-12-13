#pragma once

#include "AlignedDD4hepDetectorElement.h"

#include <JANA/JEvent.h>
#include <JANA/JFactoryT.h>

namespace telescope {

struct EventAlignmentContext {
  GeometryAlignmentService::Sequence sequence;
  GeometryAlignmentService::Version version;
  Acts::GeometryContext geometry;
};

class AlignmentContextFactory final : public JFactoryT<EventAlignmentContext> {
  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* assignment = event->GetSingle<GeometryAlignmentService::Assignment>();
    if (!assignment || !assignment->snapshot) {
      throw std::runtime_error("Source did not attach an alignment assignment");
    }
    Set(std::vector<EventAlignmentContext*>{new EventAlignmentContext{
        assignment->sequence, assignment->snapshot->version, alignmentContext(*assignment)}});
  }
};

} // namespace telescope
