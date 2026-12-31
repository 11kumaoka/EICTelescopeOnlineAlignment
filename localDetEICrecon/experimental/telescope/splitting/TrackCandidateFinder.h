// MOSAIX timeframe splitting: dependency-free event identification.
#pragma once

#include "../MosaixLayout.h"

#include <cstddef>
#include <vector>

namespace eicrecon::telescope::splitting {

struct TrackCandidateFinder {
  struct ConfigT {
    size_t nLayers = mosaix_layers::legacyCount;
    double searchTimeNs = 50000.;  // inclusive half-width about a RecHit window start
    size_t minCoincidentLayers = 5;
    size_t recoveryMinLayers = 4;
    double recoveryMaxResidualZ = 1.; // mm, independent of the seed fit
    size_t minTrackHits = 3;      // counts distinct detector layers
    size_t minCommonHits = 3;     // exact hit identity in distinct layers
    size_t searchWindowRange = 1;
    double timeResolution_MOSAIX = 50000.; // ns; fallback for unknown window end
    double maxInitialSlope = 0.10;        // transverse mm / beam-axis mm
    double maxResidual = 1.;              // mm, deliberately configurable
    double preferredSeedResidual = 0.;    // mm, optional narrower first pass for time-selected seeds
    bool shortSeeds = true;              // allow alternatives with at least four measurements
    size_t trackingLayers = 0;           // 0 uses all physical layers, otherwise popcount of tracking mask
  };
  struct Hit {
    size_t hitId;                // index in parent RecHit collection
    size_t layer;                // 0 to nLayers-1
    double x, y, z;              // global mm, beam axis = X
    double windowStart, windowEnd; // ns relative to TF; end > start
  };
  struct TrackCandidate {
    std::vector<size_t> forwardHitIds;
    std::vector<size_t> backwardHitIds;
    std::vector<size_t> commonHitIds;
    std::vector<size_t> hitIds; // union; can contain multiple hits in a layer
    size_t nLayers = 0;
    double residual = 0.;
    double peakTimeNs = 0.; // time mode only
    bool recovered = false;
  };
  using PhysicsEventMap = std::vector<TrackCandidate>;

  static PhysicsEventMap findTimeClusters(const std::vector<Hit>& hits, const ConfigT& config);
  // A child already selected in time only needs the spatial seed search.
  static PhysicsEventMap find(const std::vector<Hit>& hits, const ConfigT& config,
                              bool spatialOnly = false);

  // Spatial search for one time-selected child. Keep the preferred pass
  // first, followed by unseen paths from the full radius. Both include
  // full-length alternatives in recovery mode. Append shorter alternatives
  // last so enabling them does not renumber any existing seeds.
  static std::vector<std::vector<size_t>> seedPaths(const std::vector<Hit>& hits,
                                                    const ConfigT& config, bool recover);

private:
  static PhysicsEventMap findCandidates(const std::vector<Hit>&, const ConfigT&,
                                        bool spatialOnly, bool secondChoice);
};

} // namespace eicrecon::telescope::splitting
