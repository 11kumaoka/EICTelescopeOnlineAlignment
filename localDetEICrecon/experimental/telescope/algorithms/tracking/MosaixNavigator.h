// SPDX-License-Identifier: LGPL-3.0-or-later
#pragma once

#include "MosaixTileRetry.h"
#include <Acts/Geometry/ApproachDescriptor.hpp>
#include <Acts/Propagator/TryAllNavigator.hpp>
#include <Acts/Surfaces/SurfaceArray.hpp>
#include <utility>

namespace eicrecon::telescope {

// The CKF can restart on an earlier branch after reaching an outer boundary.
// ACTS 45.3.0 reuses the navigation state in this case. Clear the previous
// termination flag and pending targets without discarding event options.
class MosaixNavigator final : public Acts::TryAllNavigatorBase {
  Acts::TryAllNavigator navigator;
  // Empty in the normal finder. Each retry finder is local to a single seed.
  std::vector<std::uint64_t> seededTiles;

  bool seeded(const Acts::Surface& surface) const {
    return std::find(seededTiles.begin(), seededTiles.end(), surface.geometryId().value())
           != seededTiles.end();
  }

public:
  void configureTiles(Acts::TryAllNavigator::State& s) const {
    if (seededTiles.empty()) return;
    for (auto& candidate : s.navigationCandidates) {
      if (candidate.representation && seeded(*candidate.representation))
        candidate.boundaryTolerance =
            Acts::BoundaryTolerance::AbsoluteEuclidean(MosaixTileRetry::edgeMM);
    }
  }

  using State = Acts::TryAllNavigator::State;
  using Options = Acts::TryAllNavigator::Options;
  explicit MosaixNavigator(const Acts::TryAllNavigator::Config& cfg,
                           std::vector<std::uint64_t> tiles)
      : Acts::TryAllNavigatorBase(cfg, Acts::getDefaultLogger("MosaixNav", Acts::Logging::INFO)),
        navigator(cfg), seededTiles(std::move(tiles)) {}
  State makeState(const Options& opts) const { return navigator.makeState(opts); }
  Acts::Result<void> initialize(State& s, const Acts::Vector3& p,
                                const Acts::Vector3& v, Acts::Direction dir) const {
    s.navigationBreak = false;
    s.currentTargets.clear();
    auto result = navigator.initialize(s, p, v, dir);
    if (result.ok()) configureTiles(s);
    return result;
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
    if (seededTiles.empty() || s.navigationBreak) {
      navigator.handleSurfaceReached(s, p, v, surface);
      return;
    }
    // ACTS 45.3 rechecks with BoundaryTolerance::None() on arrival, even
    // when the approach was tolerant. Save the seeded intersection before
    // TryAll clears currentTargets. A portal transition always takes priority.
    const auto* volume = s.currentVolume;
    const Acts::Surface* tile = nullptr;
    for (const auto& target : s.currentTargets) {
      if (!target.isSurfaceTarget() || !seeded(target.surface())) continue;
      const auto hit = target.surface().intersect(s.options.geoContext, p, v,
                          target.boundaryTolerance(), s.options.surfaceTolerance)
                          .at(target.intersectionIndex());
      if (hit.status() != Acts::IntersectionStatus::onSurface) continue;
      tile = &target.surface();
      break;
    }
    navigator.handleSurfaceReached(s, p, v, surface);
    if (s.currentVolume != volume) {
      configureTiles(s);
    } else if (tile && !s.navigationBreak) {
      // One sensitive surface per plane, in its original ACTS frame. Never
      // project a neighbouring measurement onto a different tile.
      if (!s.currentSurface ||
          (s.currentSurface->geometryId().sensitive() && tile->associatedLayer() &&
           tile->associatedLayer() == s.currentSurface->associatedLayer()))
        s.currentSurface = tile;
    }
  }
};

} // namespace eicrecon::telescope
