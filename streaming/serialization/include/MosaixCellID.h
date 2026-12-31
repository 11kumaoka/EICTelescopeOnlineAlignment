#pragma once

#include "MosaixLayers.h"

#include <cstdint>
#include <stdexcept>

namespace eic::telescope::streaming {

// Matches geometry/mosaix/cellid.py; logical tile IDs are zero-based.
inline std::uint64_t mosaixCellID(std::uint64_t layer, std::uint64_t tile,
                                  std::uint64_t column, std::uint64_t row) {
  if (layer >= mosaix_layers::maxCount || tile > 11 || column > 155 || row > 443)
    throw std::runtime_error("MOSAIX hit coordinate out of range");
  return 201ULL | (1ULL << 17) | (layer << 11) | ((tile + 1) << 23) |
         (column << 32) | (row << 40);
}

} // namespace eic::telescope::streaming
