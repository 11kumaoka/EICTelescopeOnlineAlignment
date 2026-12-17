#pragma once

#include "MosaixTimeframeInfo.h"

#include <podio/Frame.h>

#include <cstdint>
#include <span>

namespace eic::telescope::streaming {

struct MosaixTimeframe;

struct MosaixConversionOptions {
  std::uint32_t runNumber{};
  std::uint64_t integrationWindowPs{50'000'000};
};

void validateMosaixConversionOptions(const MosaixConversionOptions& options);

struct ConvertedMosaixTimeframe {
  podio::Frame frame;
  MosaixTimeframeInfo info;
};

ConvertedMosaixTimeframe convertMosaixTimeframe(
    std::span<const std::uint8_t> bytes, const MosaixConversionOptions& options = {});

// Use the validated object directly when the receiver has decoded the payload.
ConvertedMosaixTimeframe convertMosaixTimeframe(
    const MosaixTimeframe& input, const MosaixConversionOptions& options);

} // namespace eic::telescope::streaming
