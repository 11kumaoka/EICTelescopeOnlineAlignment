#pragma once

#include <array>
#include <cstddef>
#include <vector>

namespace eicrecon::telescope::splitting {

// MOSAIX extension: TrackerHit has only one RawHit slot. Keep the full
// relation in the same event, indexed by RecHit, including repeated pixels.
struct MosaixClusterLinks {
  std::vector<std::vector<std::size_t>> members;
  // Nominal DD4hep centroid per RecHit, before the EDM float conversion.
  std::vector<std::array<double, 3>> centroidsMM;
};
inline constexpr char clusterTag[] = "MosaixClusterLinks";

} // namespace eicrecon::telescope::splitting
