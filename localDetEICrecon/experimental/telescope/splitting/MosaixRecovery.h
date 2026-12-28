#pragma once

#include <cstdlib>
#include <stdexcept>
#include <string_view>

namespace eicrecon::telescope {

// Run 93 ablation controls shared by MosaixSplitting and MosaixTracking.
struct MosaixRecovery {
  bool extraSeeds = false;
  bool backward = false;

  static MosaixRecovery parse(std::string_view mode) {
    if (mode.empty() || mode == "0") return {};
    if (mode == "1") return {true, true};
    if (mode == "seeds") return {true, false};
    if (mode == "backward") return {false, true};
    throw std::invalid_argument("MOSAIX_RECOVERY_TRACKING must be 0, 1, seeds or backward");
  }

  static MosaixRecovery configured() {
    const auto* value = std::getenv("MOSAIX_RECOVERY_TRACKING");
    return parse(value ? value : "");
  }
};

} // namespace eicrecon::telescope
