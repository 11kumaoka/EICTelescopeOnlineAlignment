#pragma once

#include <array>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace eic::telescope::streaming {

// All boundaries are in unwrapped board ticks. No fabricated point time
// or estimated precision is assigned to a readout window.
struct MosaixTimeframeInfo {
  struct Tick {
    std::uint64_t numerator, denominator;
  };
  struct Hit {
    unsigned layer;
    std::uint64_t sequence;
    Tick start;
    std::optional<Tick> end;
    bool closed;
    bool late;
  };
  std::uint64_t index{}, boardHz{}, start{}, end{};
  bool complete{};
  std::string publication;
  std::vector<std::string> missingWatermarks, unresolvedLayers, boardIssues;
  std::array<std::vector<std::string>, 6> layerIssues;
  std::vector<Hit> hits; // same index as MosaixRawHits, including repeated cells
};

} // namespace eic::telescope::streaming
