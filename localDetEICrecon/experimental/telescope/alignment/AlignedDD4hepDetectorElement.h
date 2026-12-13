#pragma once

#include "AlignmentService.h"

#include <ActsPlugins/DD4hep/DD4hepDetectorElement.hpp>

#include <unordered_map>

namespace telescope {

// Absolute ACTS local-to-global transforms keyed by DD4hep sensor volume ID.
// Omitted sensors retain the startup geometry. Each snapshot owns its store.
using SensorTransforms =
    std::unordered_map<ActsPlugins::DD4hepDetectorElement::DD4hepVolumeID, Acts::Transform3>;
using GeometryAlignmentService = AlignmentService<SensorTransforms>;

inline Acts::GeometryContext alignmentContext(
    const GeometryAlignmentService::Assignment& assignment) {
  if (!assignment.snapshot) {
    throw std::invalid_argument("Missing assigned alignment snapshot");
  }
  return Acts::GeometryContext{assignment.snapshot};
}

class AlignedDD4hepDetectorElement final : public ActsPlugins::DD4hepDetectorElement {
public:
  using DD4hepDetectorElement::DD4hepDetectorElement;

  const Acts::Transform3& localToGlobalTransform(
      const Acts::GeometryContext& context) const override {
    const auto* snapshot = context.maybeGet<GeometryAlignmentService::SnapshotPtr>();
    if (snapshot && *snapshot) {
      const auto& transforms = (*snapshot)->correction;
      if (const auto transform = transforms.find(identifier()); transform != transforms.end()) {
        return transform->second;
      }
    }
    return nominalTransform();
  }
};

} // namespace telescope
