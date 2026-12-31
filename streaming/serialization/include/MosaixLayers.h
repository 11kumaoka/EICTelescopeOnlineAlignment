#pragma once

#include <stdexcept>

// Logical layer IDs index sensitive planes in beam order. The DAQ plane
// numbers may differ. Old MXTF frames omit the mask and imply six planes.
namespace mosaix_layers {
inline constexpr unsigned legacyCount = 6;
inline constexpr unsigned maxCount = 7;
inline constexpr unsigned legacyMask = (1u << legacyCount) - 1;
inline constexpr unsigned maxMask = (1u << maxCount) - 1;

inline unsigned checkedCount(unsigned n) {
  if (n < 4 || n > maxCount)
    throw std::invalid_argument("Expected 4 to 7 MOSAIX sensitive layers");
  return n;
}
} // namespace mosaix_layers
