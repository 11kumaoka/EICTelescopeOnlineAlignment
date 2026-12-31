#pragma once

#include "../MosaixLayout.h"

#include <cstddef>
#include <cstdint>
#include <string>
#include <unordered_set>
#include <vector>

namespace eicrecon::telescope::splitting {

using MosaixPixelMask = std::unordered_set<std::uint64_t>;
MosaixPixelMask loadPixelMask(const std::string& path, unsigned layers = mosaix_layers::legacyCount);

// Indices refer to the original Timeslice collection, including repeated hits.
struct MosaixMaskedHits {
  std::vector<std::size_t> indices;
};
inline constexpr char maskedTag[] = "MosaixMaskedHits";

} // namespace eicrecon::telescope::splitting
