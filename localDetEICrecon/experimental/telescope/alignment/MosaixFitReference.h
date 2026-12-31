#pragma once

#include "NativeMilleModel.h"
#include <bit>
#include <cmath>
#include <stdexcept>

namespace eicrecon::telescope {

// The linearization point for a recovered trajectory must not depend on the
// excluded cluster, even indirectly through the seed. Fit a straight
// line to the retained calibrated points in this event's geometry. Mille then
// re-fits the four local parameters with the native measurement weights.
// Zero field and no material are enforced separately by NativeMilleModel.
template<class Track, class States>
Acts::BoundTrackParameters mosaixFitReference(const Track& track, const States& states,
                                              const Acts::GeometryContext& gctx, unsigned mask) {
  const auto& first = states.begin()->second;
  Acts::BoundVector parameters = first.smoothed();
  if (track.nOutliers()) {
    if (states.size() < 4 || states.size() != track.nMeasurements() || track.nOutliers() != 1 ||
        !mask || !states.count(std::countr_zero(mask)) || !states.count(std::bit_width(mask) - 1))
      throw std::runtime_error("Invalid MOSAIX refit after outlier exclusion");
    // Centered sums avoid cancellation at the absolute beam positions.
    Acts::Vector3 center = Acts::Vector3::Zero(), sums = Acts::Vector3::Zero();
    int count = 0;
    for (const auto& item : states) {
      const auto& state = item.second;
      if (state.typeFlags().isOutlier() || !state.typeFlags().isMeasurement())
        throw std::runtime_error("Non-measurement in MOSAIX refit");
      const Acts::Vector2 loc = state.template calibrated<2>();
      const Acts::Vector3 pos = state.referenceSurface().localToGlobalTransform(gctx)
                               * Acts::Vector3(loc[0], loc[1], 0.);
      const Acts::Vector3 delta = pos - center;
      center += delta / (++count);
      sums += delta.x() * (pos - center);
    }
    if (!sums.allFinite() || !(sums.x() > 0.) || !center.allFinite())
      throw std::runtime_error("Invalid MOSAIX refit lever arm");
    const Acts::Vector3 direction = sums.normalized();
    parameters.head<2>() = rayMeasurement(first.referenceSurface().localToGlobalTransform(gctx),
                                          center, direction);
    parameters[Acts::eBoundPhi] = std::atan2(direction.y(), direction.x());
    parameters[Acts::eBoundTheta] = std::acos(direction.z());
  }
  // q/p and time have zero measurement derivatives in this model. The
  // covariance is for ACTS transport only, never a prior in the Mille fit.
  return Acts::BoundTrackParameters(first.referenceSurface().getSharedPtr(), parameters,
                                    first.smoothedCovariance(), track.particleHypothesis());
}

} // namespace eicrecon::telescope
