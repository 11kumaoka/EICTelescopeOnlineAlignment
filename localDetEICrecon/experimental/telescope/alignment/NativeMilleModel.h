// Experimental deterministic measurement equations; no fit or Geometry update.
#pragma once

#if __has_include(<Acts/EventData/BoundTrackParameters.hpp>)
#include <Acts/EventData/BoundTrackParameters.hpp>
#else
#include <Acts/EventData/TrackParameters.hpp>
#endif

#include <algorithms/tracking/ActsGeometryProvider.h>
#include <Eigen/Cholesky>
#include <cmath>
#include <stdexcept>
namespace eicrecon::telescope {
struct NonFiniteDerivative : std::runtime_error {
  const char* matrix;
  int row, column;
  const char* kind;
  NonFiniteDerivative(const char* name, int r, int c, double value)
      : std::runtime_error("Non-finite native measurement derivatives"),
        matrix(name), row(r), column(c),
        kind(std::isnan(value) ? "NaN" : (value < 0 ? "-Inf" : "+Inf")) {}

  template <class Matrix>
  static void check(const char* name, const Matrix& values) {
    if (values.allFinite()) return;
    for (int r = 0; r < values.rows(); ++r)
      for (int c = 0; c < values.cols(); ++c)
        if (!std::isfinite(values(r,c))) throw NonFiniteDerivative(name, r, c, values(r,c));
    throw std::logic_error("Derivative matrix validity changed during inspection");
  }
};

struct NativeEquation {
  Acts::Vector2 prediction;
  Acts::Matrix<2,4> local;
  // Physical Global translations (mm), then Global rotation increments (rad).
  Acts::Matrix<2,6> global;
};
// Valid only with zero field, no ACTS material/process noise and loc0/loc1 readout.
// Reference coordinates are (loc0,loc1,phi,theta); q/p and time are unmeasured.
NativeEquation nativeEquation(const ActsGeometryProvider& geometry,
    const Acts::BoundTrackParameters& reference, const Acts::Surface& surface);
NativeEquation nativeEquation(const ActsGeometryProvider& geometry,
    const Acts::BoundTrackParameters& reference, const Acts::Surface& surface,
    const Acts::GeometryContext& gctx);
void requireDeterministicGeometry(const ActsGeometryProvider& geometry);
// Independent ray/plane calculation for finite differences only.
Acts::Vector2 rayMeasurement(const Acts::Transform3& transform,
    const Acts::Vector3& position, const Acts::Vector3& direction);
}
