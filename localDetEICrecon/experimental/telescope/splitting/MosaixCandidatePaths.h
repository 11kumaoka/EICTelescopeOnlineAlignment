#pragma once

#include "../MosaixLayout.h"

#include "TrackCandidateFinder.h"
#include <optional>
#include <cstddef>
#include <vector>

namespace eicrecon::telescope::splitting {

// In-memory seed input. Indices refer to MosaixRecHits in the child event.
struct MosaixCandidatePaths {
  unsigned activeLayerMask = mosaix_layers::legacyMask;
  std::vector<unsigned> layers;
  std::vector<std::size_t> forward, backward;
  // Time-selected children have no privileged direction or track. Search
  // for seed paths lazily, only when the child requests MosaixSeeds.
  std::optional<TrackCandidateFinder::ConfigT> seedSearch;
};

} // namespace eicrecon::telescope::splitting
