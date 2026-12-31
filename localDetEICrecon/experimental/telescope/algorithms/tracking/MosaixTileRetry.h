// SPDX-License-Identifier: LGPL-3.0-or-later
#pragma once

#include "../../MosaixLayout.h"
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <stdexcept>
#include <string_view>
#include <vector>

namespace eicrecon::telescope {

// A retry belongs to one existing seed. The navigator sees only its actual
// sensitive surfaces. Acceptance requires the same source links, including
// the hit that motivated the retry. Neither outliers nor holes count.
struct MosaixTileRetry {
  static constexpr double edgeMM = 0.1;
  std::size_t seed = 0;
  std::vector<std::size_t> measurements;
  std::vector<std::uint64_t> surfaces;
  bool crossesEdge = false;

  static bool parse(std::string_view mode) {
    if (mode.empty() || mode == "1") return true;
    if (mode == "0") return false;
    throw std::invalid_argument("MOSAIX_TILE_RETRY must be 0 or 1");
  }

  static bool configured() {
    const auto* mode = std::getenv("MOSAIX_TILE_RETRY");
    return parse(mode ? mode : "");
  }

  bool add(std::size_t measurement, std::uint64_t surface, bool inside, bool withinTolerance) {
    if (!withinTolerance || !surface ||
        std::find(surfaces.begin(), surfaces.end(), surface) != surfaces.end() ||
        std::find(measurements.begin(), measurements.end(), measurement) != measurements.end())
      return false;
    measurements.push_back(measurement);
    surfaces.push_back(surface);
    crossesEdge |= !inside;
    return true;
  }

  static bool retryLength(std::size_t size, unsigned physicalLayers) {
    // Preserve the established four/five-point paths, plus six-of-seven seeds.
    return size >= 4 && size <= physicalLayers && (size <= 5 || size < physicalLayers);
  }

  bool eligible(unsigned physicalLayers = mosaix_layers::legacyCount) const {
    return crossesEdge && retryLength(measurements.size(), physicalLayers);
  }

  bool coveredBy(const std::vector<std::size_t>& used) const {
    return std::all_of(measurements.begin(), measurements.end(), [&](auto i) {
      return std::find(used.begin(), used.end(), i) != used.end();
    });
  }
};

} // namespace eicrecon::telescope
