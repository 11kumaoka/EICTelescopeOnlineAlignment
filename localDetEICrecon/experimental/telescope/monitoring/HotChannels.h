#pragma once

#include "../MosaixLayout.h"

#include <array>
#include <cstdint>
#include <set>
#include <tuple>
#include <unordered_map>
#include <nlohmann/json.hpp>

namespace mosaix::monitoring {

// Updated under the parent monitoring lock. The serial counts accepted
// parents, so repeated TF IDs across runs and out-of-order workers are safe.
class HotChannels {
  struct Counts {
    std::uint64_t hits = 0, frames = 0, last = 0;
    bool masked = false;
  };
  static constexpr unsigned limit = 50;
  using Rank = std::tuple<std::uint64_t, std::uint64_t, std::uint64_t>;
  std::array<std::set<Rank>, mosaix_layers::maxCount> leaders;
  std::unordered_map<std::uint64_t, Counts> counts;
  std::uint64_t accepted = 0;

public:
  void beginFrame() { ++accepted; }

  void hit(std::uint64_t id, bool masked) {
    auto& c = counts[id];
    auto& top = leaders.at((id >> 11) & 63);
    if (c.frames >= 3) top.erase({c.frames, c.hits, id});
    ++c.hits;
    c.masked = masked;
    if (c.last != accepted) {
      ++c.frames;
      c.last = accepted;
    }
    // Ranks only increase. No full-detector scan is needed on snapshot.
    if (c.frames >= 3) {
      top.emplace(c.frames, c.hits, id);
      if (top.size() > limit) top.erase(top.begin());
    }
  }

  nlohmann::json summary() const {
    auto rows = nlohmann::json::array();
    for (unsigned layer = 0; layer < leaders.size(); ++layer) {
      for (const auto& [frames, hits, id] : leaders[layer]) {
        rows.push_back({{"layer", layer}, {"tile", ((id >> 23) & 15) - 1},
                        {"column", (id >> 32) & 255}, {"row", (id >> 40) & 511},
                        {"hits", hits}, {"frames", frames}, {"masked", counts.at(id).masked}});
      }
    }
    return {{"accepted", accepted}, {"min_frames", 3}, {"limit_per_layer", limit}, {"channels", rows}};
  }
};

} // namespace mosaix::monitoring
