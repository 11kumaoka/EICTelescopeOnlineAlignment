#pragma once

#include <cstdlib>
#include <stdexcept>
#include <string_view>

namespace eicrecon::telescope {

// Run 93 ablation controls shared by MosaixSplitting and MosaixTracking.
struct MosaixRecovery {
  bool extraSeeds = false;
  bool backward = false;
  bool shortSeeds = false;

  static MosaixRecovery parse(std::string_view mode, std::string_view shortSeeds = "1") {
    if (shortSeeds != "0" && shortSeeds != "1")
      throw std::invalid_argument("MOSAIX_SHORT_SEEDS must be 0 or 1");
    if (mode.empty() || mode == "0") return {};
    if (mode == "1") return {true, true, shortSeeds == "1"};
    if (mode == "seeds") return {true, false, shortSeeds == "1"};
    if (mode == "backward") return {false, true, false};
    throw std::invalid_argument("MOSAIX_RECOVERY_TRACKING must be 0, 1, seeds or backward");
  }

  static MosaixRecovery configured() {
    const auto* value = std::getenv("MOSAIX_RECOVERY_TRACKING");
    const auto* shortSeeds = std::getenv("MOSAIX_SHORT_SEEDS");
    return parse(value ? value : "", shortSeeds ? shortSeeds : "1");
  }
};

} // namespace eicrecon::telescope
