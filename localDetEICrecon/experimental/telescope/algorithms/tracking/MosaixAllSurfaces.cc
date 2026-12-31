// SPDX-License-Identifier: LGPL-3.0-or-later
// This translation unit is linked to MosaixTracking, never
// TelescopeTracking. The geometry provider, source links, field and cuts stay
// unchanged. The independent probe runs through the same finder before replay.
#include "MosaixNavigator.h"
#include <Acts/Geometry/ApproachDescriptor.hpp>
#include <Acts/Geometry/Layer.hpp>
#include <Acts/Geometry/TrackingGeometry.hpp>
#include <Acts/Geometry/TrackingVolume.hpp>
#include <Acts/Propagator/EigenStepper.hpp>
#include <Acts/Propagator/Navigator.hpp>
#include <Acts/Propagator/Propagator.hpp>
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
std::shared_ptr<API::CKFTrackingFunction> makeFinder(
    std::shared_ptr<const Acts::TrackingGeometry> geo,
    std::shared_ptr<const Acts::MagneticFieldProvider> field, const Acts::Logger& log,
    std::vector<std::uint64_t> tiles) {
  Acts::TryAllNavigator::Config cfg{.trackingGeometry=std::move(geo)};
  cfg.resolvePassive = false;
  cfg.resolveMaterial = true;
  cfg.resolveSensitive = true;
  cfg.boundaryToleranceSurfaceApproach = Acts::BoundaryTolerance::None();
  Prop prop{Acts::EigenStepper<>(std::move(field)), MosaixNavigator(cfg, std::move(tiles))};
  return std::make_shared<Finder>(std::move(prop), log);
}
} // namespace

std::shared_ptr<::eicrecon::CKFTracking::CKFTrackingFunction> makeMosaixTileRetry(
    std::shared_ptr<const Acts::TrackingGeometry> geo,
    std::shared_ptr<const Acts::MagneticFieldProvider> field, const Acts::Logger& log,
    const MosaixTileRetry& retry) {
  return makeFinder(std::move(geo), std::move(field), log, retry.surfaces);
}

std::shared_ptr<::eicrecon::CKFTracking::CKFTrackingFunction> makeMosaixAllSurfaces(
    std::shared_ptr<const Acts::TrackingGeometry> geo,
    std::shared_ptr<const Acts::MagneticFieldProvider> field, const Acts::Logger& log,
    unsigned physicalLayers) {
  // NavigationHelpers in ACTS 45.3.0 expects confinedLayers() on leaf volumes.
  // Fail closed on an unexpected arrangement, before any event is processed.
  std::set<const Acts::Surface*> sensors;
  std::size_t layers = 0;
  geo->highestTrackingVolume()->visitVolumes([&](const Acts::TrackingVolume* volume) {
    if (!volume->confinedLayers()) {
      if (!volume->confinedVolumes())
        throw std::runtime_error("MOSAIX navigator encountered a leaf volume without a layer array");
      return;
    }
    for (const auto& layer : volume->confinedLayers()->arrayObjects()) {
      if (const auto* grid = layer->surfaceArray(); grid && !grid->surfaces().empty()) {
        if (grid->surfaces().size() != 12)
          throw std::runtime_error("MOSAIX navigator expected 12 MOSAIX tiles per active layer");
        ++layers;
        for (const auto* s : grid->surfaces()) sensors.insert(s);
      }
    }
  });
  if (layers != physicalLayers || sensors.size() != layers * 12)
    throw std::runtime_error("MOSAIX navigator tile surfaces disagree with the configured layer count");
  std::clog << "MOSAIX CKF: TryAllNavigator, " << layers << " x 12 finite tile surfaces" << std::endl;
  return makeFinder(std::move(geo), std::move(field), log, {});
}
} // namespace eicrecon::telescope
