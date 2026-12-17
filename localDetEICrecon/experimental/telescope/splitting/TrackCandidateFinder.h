// MOSAIX timeframe splitting: dependency-free event identification.
#pragma once

#include <cstddef>
#include <vector>

namespace eicrecon::telescope::splitting {

struct TrackCandidateFinder {
  struct ConfigT {
    size_t nLayers = 6;
    size_t minTrackHits = 3;      // counts distinct detector layers
    size_t minCommonHits = 3;     // exact hit identity in distinct layers
    size_t searchWindowRange = 1;
    double timeResolution_MOSAIX = 50000.; // ns; fallback for unknown window end
    double maxInitialSlope = 0.10;        // transverse mm / beam-axis mm
    double maxResidual = 1.;              // mm, deliberately configurable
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
  };
  using PhysicsEventMap = std::vector<TrackCandidate>;

  static PhysicsEventMap find(const std::vector<Hit>& hits, const ConfigT& config);
};

} // namespace eicrecon::telescope::splitting
