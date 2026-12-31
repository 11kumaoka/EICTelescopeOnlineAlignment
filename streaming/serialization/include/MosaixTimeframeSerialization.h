#pragma once

#include "MosaixLayers.h"

#include <cstdint>
#include <span>
#include <vector>

namespace eic::telescope::streaming {

struct MosaixHit {
  std::uint8_t layer;
  std::uint8_t tile;
  std::uint16_t column;
  std::uint16_t row;
  std::uint32_t window;

  bool operator==(const MosaixHit&) const = default;
};

struct MosaixTimeframe {
  std::uint64_t timeframeId;
  std::vector<MosaixHit> hits;
  std::uint8_t activeLayerMask{mosaix_layers::legacyMask};

  bool operator==(const MosaixTimeframe&) const = default;
};

std::vector<std::uint8_t> serializeMosaixCommonTimeframe(
    const MosaixTimeframe& timeframe);
MosaixTimeframe deserializeMosaixCommonTimeframe(
    std::span<const std::uint8_t> bytes);

} // namespace eic::telescope::streaming
