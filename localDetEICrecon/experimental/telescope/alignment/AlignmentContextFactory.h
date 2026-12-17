#pragma once

#include "AlignedDD4hepDetectorElement.h"

#include <JANA/JEvent.h>
#include <JANA/JFactoryT.h>

namespace telescope {

inline constexpr char kMosaixAlignmentAssignment[] = "MosaixAlignmentAssignment";

struct EventAlignmentContext {
  GeometryAlignmentService::Sequence sequence;
  GeometryAlignmentService::Version version;
  Acts::GeometryContext geometry;
};

class AlignmentContextFactory final : public JFactoryT<EventAlignmentContext> {
public:
  AlignmentContextFactory() { SetTag("TelescopeAlignment"); }

private:
  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto assignments = event->Get<GeometryAlignmentService::Assignment>("", false);
    if (assignments.empty()) {
      Set(std::vector<EventAlignmentContext*>{});
      return;
    }
    if (assignments.size() != 1 || !assignments.front()->snapshot) {
      throw std::runtime_error("Invalid input alignment assignment");
    }
    const auto* assignment = assignments.front();
    Set(std::vector<EventAlignmentContext*>{new EventAlignmentContext{
        assignment->sequence, assignment->snapshot->version, alignmentContext(*assignment)}});
  }
};

} // namespace telescope
