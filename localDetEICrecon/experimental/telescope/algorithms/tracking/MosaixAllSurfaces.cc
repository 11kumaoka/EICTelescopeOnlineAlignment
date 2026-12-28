// SPDX-License-Identifier: LGPL-3.0-or-later
// Run 93 only. This translation unit is linked to MosaixTracking, never
// TelescopeTracking. The geometry provider, source links, field and cuts stay
// unchanged. The independent probe runs through the same finder before replay.
#include <Acts/Geometry/ApproachDescriptor.hpp>
#include <Acts/Geometry/Layer.hpp>
#include <Acts/Geometry/TrackingGeometry.hpp>
#include <Acts/Geometry/TrackingVolume.hpp>
#include <Acts/Propagator/EigenStepper.hpp>
#include <Acts/Propagator/Navigator.hpp>
#include <Acts/Propagator/Propagator.hpp>
#include <Acts/Propagator/TryAllNavigator.hpp>
#include <Acts/Surfaces/SurfaceArray.hpp>
#include <Acts/TrackFinding/CombinatorialKalmanFilter.hpp>
#include <ActsExamples/EventData/Track.hpp>
#include <algorithms/tracking/CKFTracking.h>
#include <iostream>
#include <stdexcept>
#include <utility>
#include <set>

namespace eicrecon::telescope {
namespace {
using API = ::eicrecon::CKFTracking;

// The CKF can restart on an earlier branch after reaching an outer boundary.
// ACTS 45.3.0 reuses the navigation state in this case. Clear the previous
// termination flag and pending targets without discarding event options.
class MosaixNavigator final : public Acts::TryAllNavigatorBase {
  Acts::TryAllNavigator navigator;
public:
  using State = Acts::TryAllNavigator::State;
  using Options = Acts::TryAllNavigator::Options;
  explicit MosaixNavigator(const Acts::TryAllNavigator::Config& cfg)
      : Acts::TryAllNavigatorBase(cfg, Acts::getDefaultLogger("MosaixNav", Acts::Logging::INFO)),
        navigator(cfg) {}
  State makeState(const Options& opts) const { return navigator.makeState(opts); }
  Acts::Result<void> initialize(State& s, const Acts::Vector3& p,
                                const Acts::Vector3& v, Acts::Direction dir) const {
    s.navigationBreak = false;
    s.currentTargets.clear();
    return navigator.initialize(s, p, v, dir);
  }
  Acts::NavigationTarget nextTarget(State& s, const Acts::Vector3& p,
                                    const Acts::Vector3& v) const {
    return navigator.nextTarget(s, p, v);
  }
  bool checkTargetValid(const State& s, const Acts::Vector3& p, const Acts::Vector3& v) const {
    return navigator.checkTargetValid(s, p, v);
  }
  void handleSurfaceReached(State& s, const Acts::Vector3& p, const Acts::Vector3& v,
                            const Acts::Surface& surface) const {
    navigator.handleSurfaceReached(s, p, v, surface);
  }
};

using Prop = Acts::Propagator<Acts::EigenStepper<>, MosaixNavigator>;
using Filter = Acts::CombinatorialKalmanFilter<Prop, ActsExamples::TrackContainer>;

class Finder final : public API::CKFTrackingFunction {
  Filter filter;
public:
  Finder(Prop&& prop, const Acts::Logger& log)
    : filter(std::move(prop), log.cloneWithSuffix("MosaixTryAllCKF")) {}
  API::TrackFinderResult operator()(const ActsExamples::TrackParameters& initial,
      const API::TrackFinderOptions& options, ActsExamples::TrackContainer& tracks) const override {
    return filter.findTracks(initial, options, tracks);
  }
};
} // namespace

std::shared_ptr<::eicrecon::CKFTracking::CKFTrackingFunction> makeMosaixAllSurfaces(
    std::shared_ptr<const Acts::TrackingGeometry> geo,
    std::shared_ptr<const Acts::MagneticFieldProvider> field, const Acts::Logger& log) {
  // NavigationHelpers in ACTS 45.3.0 expects confinedLayers() on leaf volumes.
  // Fail closed on an unexpected arrangement, before any event is processed.
  std::set<const Acts::Surface*> sensors;
  std::size_t layers = 0;
  geo->highestTrackingVolume()->visitVolumes([&](const Acts::TrackingVolume* volume) {
    if (!volume->confinedLayers()) {
      if (!volume->confinedVolumes())
        throw std::runtime_error("Run93 navigator encountered a leaf volume without a layer array");
      return;
    }
    for (const auto& layer : volume->confinedLayers()->arrayObjects()) {
      if (const auto* grid = layer->surfaceArray(); grid && !grid->surfaces().empty()) {
        if (grid->surfaces().size() != 12)
          throw std::runtime_error("Run93 navigator expected 12 MOSAIX tiles per active layer");
        ++layers;
        for (const auto* s : grid->surfaces()) sensors.insert(s);
      }
    }
  });
  if (layers != 6 || sensors.size() != 72)
    throw std::runtime_error("Run93 navigator expected six planes with 72 distinct tile surfaces");
  Acts::TryAllNavigator::Config cfg{.trackingGeometry=std::move(geo)};
  cfg.resolvePassive = false;
  cfg.resolveMaterial = true;
  cfg.resolveSensitive = true;
  cfg.boundaryToleranceSurfaceApproach = Acts::BoundaryTolerance::None();
  std::clog << "MOSAIX Run93 CKF: TryAllNavigator, 6 x 12 finite tile surfaces" << std::endl;
  Prop prop{Acts::EigenStepper<>(std::move(field)), MosaixNavigator(cfg)};
  return std::make_shared<Finder>(std::move(prop), log);
}
} // namespace eicrecon::telescope
