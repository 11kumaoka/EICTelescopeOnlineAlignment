#pragma once

#include <cstddef>
#include <vector>

namespace eicrecon::telescope::splitting {

// In-memory seed input. Indices refer to MosaixRecHits in the child event.
struct MosaixCandidatePaths {
  unsigned activeLayerMask = 0x3f;
  std::vector<unsigned> layers;
  std::vector<std::size_t> forward, backward;
};

} // namespace eicrecon::telescope::splitting
