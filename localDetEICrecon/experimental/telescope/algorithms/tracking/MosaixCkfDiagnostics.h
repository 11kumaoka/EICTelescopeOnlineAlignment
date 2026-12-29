#pragma once

#include "MosaixTileRetry.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <map>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace eicrecon::telescope {

// Physical direction and charge are unchanged in the backward propagation.
// A MOSAIX seed is a straight line with unit direction in native mm units.
inline double mosaixDownstreamPath(double startX, double lastX, double dirX) {
  if (!(dirX>0.) || !(lastX>startX) || !std::isfinite(lastX+startX+dirX))
    throw std::runtime_error("Invalid MOSAIX seed direction or downstream endpoint");
  return (lastX + 1. - startX) / dirX;
}

// Identify fits by source links, independent of the state traversal order.
// Keep all original forward candidates. A 4+2 fit and its reverse can share
// only two used hits despite referring to the exact same six clusters.
class MosaixPassMatches {
  using Ids = std::vector<std::size_t>;
  std::set<Ids> usedSets;
  std::map<Ids, std::size_t> bestSize;

public:
  bool covers(const MosaixTileRetry& retry) const {
    return std::any_of(usedSets.begin(), usedSets.end(),
                       [&](const Ids& ids) { return retry.coveredBy(ids); });
  }

  bool duplicate(Ids used, Ids excluded, bool backward) {
    std::sort(used.begin(),used.end());
    if (backward && usedSets.count(used)) return true;
    excluded.insert(excluded.end(),used.begin(),used.end());
    std::sort(excluded.begin(),excluded.end());
    auto& best = bestSize[excluded];
    if (backward && best>=used.size()) return true;
    best=std::max(best,used.size());
    usedSets.insert(used);
    return false;
  }
};

// One event-local result, owned by JANA. There can be multiple terminal
// branches for each (seed, direction), even when none reaches smoothing.
struct MosaixCkfDiagnostics {
  struct SurfaceState {
    // Retained-state traversal index, with zero at the seed end.
    std::size_t traversal = 0;
    std::string surfaceId; // ACTS uint64 identifiers exceed JavaScript's integer precision.
    std::optional<std::array<double,2>> predictedLocalMM;
    std::optional<bool> insideBounds;
  };
  struct NonSourceState : SurfaceState {
    bool hole = false;
  };
  struct State : SurfaceState {
    std::size_t measurement;
    double chi2;
    bool outlier;
    // Measured minus predicted in the tile frame (mm) and the two
    // marginal standard deviations of the innovation (mm).
    std::optional<std::array<double,2>> residualMM, sigmaMM;
    std::optional<std::array<std::array<double,2>,2>> innovationCovarianceMM2;
  };
  struct Attempt {
    std::size_t seed;
    bool backward;
    std::string status;
    std::size_t measurements = 0;
    std::size_t outliers = 0;
    std::vector<State> states;
    std::string error;
    // Only states retained on this terminal branch. Not a navigator trace.
    std::vector<NonSourceState> nonSourceStates{};
    bool tileRetry = false;
  };
  bool capture = false;
  std::size_t seedCount = 0;
  std::size_t tileRetrySeeds = 0;
  std::vector<Attempt> attempts;
};

} // namespace eicrecon::telescope
