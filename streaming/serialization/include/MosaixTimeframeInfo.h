#pragma once

#include <array>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

namespace eic::telescope::streaming {

struct MosaixTimeframeInfo {
  enum class TimeBasis { BoardTicks, DirectNominalWindow, TfRelativeWindow };
  struct Tick {
    std::uint64_t numerator, denominator;
  };
  struct NominalWindow {
    std::optional<std::uint64_t> absoluteWindow;
    std::uint64_t relativeWindow;
    Tick startSeconds, durationSeconds;
  };
  struct Hit {
    unsigned layer;
    std::optional<std::uint64_t> sequence;
    Tick start;
    std::optional<Tick> end;
    bool closed;
    bool late;
    std::optional<NominalWindow> nominal;
  };
  TimeBasis timeBasis{TimeBasis::BoardTicks};
  std::uint64_t index{}, boardHz{}, start{}, end{};
  bool complete{};
  // Present only when actually observed in a direct MXCR parent.
  std::optional<std::array<std::uint64_t, 2>> triggerIds;
  std::string publication;
  std::vector<std::string> missingWatermarks, unresolvedLayers, boardIssues;
  std::array<std::vector<std::string>, 6> layerIssues;
  std::uint8_t activeLayerMask{0x3f}; // ETFB and legacy MXTF use all six layers.
  std::vector<Hit> hits; // same index as MosaixRawHits, including repeated cells
};

} // namespace eic::telescope::streaming
