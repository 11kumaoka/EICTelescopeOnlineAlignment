#pragma once

#include "MosaixTimeframeInfo.h"
#include <podio/Frame.h>

#include <cstddef>
#include <cstdint>
#include <span>
#include <string>
#include <string_view>
#include <vector>

namespace eic::telescope::streaming {

inline constexpr std::uint32_t kWireSchemaVersion = 1;
inline constexpr std::uint32_t kMosaixWireVersion = 2;
inline constexpr std::string_view kFileIdentifier = "ETFB";

struct BuilderAllocationStats {
  std::size_t allocationCalls{};
  std::size_t deallocationCalls{};
  std::size_t totalRequestedBytes{};
  std::size_t peakLiveBytes{};
};

struct TimeframeMetadata {
  std::string category;
  std::uint64_t sourceEntry{};
  std::vector<std::string> collectionNames;
  std::size_t eventHeaderObjects{};
  std::size_t rawTrackerHitObjects{};
  std::string mosaixTF;
};

struct SerializedTimeframe {
  std::vector<std::uint8_t> bytes;
  BuilderAllocationStats builderAllocations;
  TimeframeMetadata metadata;
};

struct DecodedTimeframe {
  podio::Frame frame;
  TimeframeMetadata metadata;
  std::optional<MosaixTimeframeInfo> parent;
};

SerializedTimeframe serializeTimeframe(const podio::Frame& frame,
                                       std::string_view category,
                                       std::uint64_t sourceEntry);

// Project a validated online parent into EventHeader and MosaixRawHits.
// The original metadata is preserved verbatim in the ETFB v2 envelope.
SerializedTimeframe serializeMosaixTimeframe(std::string_view json);

TimeframeMetadata inspectTimeframe(std::span<const std::uint8_t> bytes);

DecodedTimeframe deserializeTimeframe(std::span<const std::uint8_t> bytes);

// Throws on any collection-name/type/schema/order/value difference. Collection
// lookup order inside podio::Frame is not a public ordering contract; hit order
// and the collection order stored in the FlatBuffer are exact.
void requireEquivalentFrames(const podio::Frame& expected,
                             const podio::Frame& actual);

} // namespace eic::telescope::streaming
