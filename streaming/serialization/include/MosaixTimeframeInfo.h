#pragma once

#include <array>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace eic::telescope::streaming {

// Legacy boundaries are in unwrapped board ticks. Direct MXCR parents instead
// provide a local window coordinate and nominal seconds per clock tick.
struct MosaixTimeframeInfo {
  struct Tick {
    std::uint64_t numerator, denominator;
  };
  struct NominalWindow {
    std::uint64_t absoluteWindow, relativeWindow;
    Tick startSeconds, durationSeconds;
  };
  struct Hit {
    unsigned layer;
    std::uint64_t sequence;
    Tick start;
    std::optional<Tick> end;
    bool closed;
    bool late;
    std::optional<NominalWindow> nominal;
  };
  std::uint64_t index{}, boardHz{}, start{}, end{};
  bool complete{};
  // Present for a direct MXCR parent. Legacy board coordinates then have
  // no meaning and the EventHeader time is unavailable (encoded as zero).
  std::optional<std::array<std::uint64_t, 2>> triggerIds;
  std::string publication;
  std::vector<std::string> missingWatermarks, unresolvedLayers, boardIssues;
  std::array<std::vector<std::string>, 6> layerIssues;
  std::vector<Hit> hits; // same index as MosaixRawHits, including repeated cells
};

} // namespace eic::telescope::streaming
