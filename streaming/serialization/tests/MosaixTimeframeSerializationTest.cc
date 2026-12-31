#include "MosaixTimeframeSerialization.h"
#include "MosaixTimeframe_generated.h"
#include "TelescopeTimeframeSerialization.h"

#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <flatbuffers/flatbuffers.h>
#include <podio/Frame.h>

#include <cstddef>
#include <cstdint>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <utility>
#include <vector>

namespace {
using namespace eic::telescope::streaming;

void require(bool condition, const char* message) {
  if (!condition) throw std::runtime_error(message);
}

template <typename F>
void requireRejected(F&& operation, const char* message) {
  try {
    operation();
  } catch (const std::runtime_error&) {
    return;
  }
  throw std::runtime_error(message);
}

std::vector<std::uint8_t> rawBuffer(flatbuffers::Optional<std::uint64_t> id,
                                    const std::vector<mosaix_fb::Hit>& hits = {}) {
  flatbuffers::FlatBufferBuilder builder;
  const auto entries = builder.CreateVectorOfStructs(hits);
  const auto root = mosaix_fb::CreateTimeframe(builder, id, entries);
  mosaix_fb::FinishTimeframeBuffer(builder, root);
  return {builder.GetBufferPointer(), builder.GetBufferPointer() + builder.GetSize()};
}

void testRoundTrip() {
  const MosaixTimeframe sparse{0, {}, 0x17};
  require(deserializeMosaixCommonTimeframe(serializeMosaixCommonTimeframe(sparse)) == sparse,
          "empty sparse TF lost active layers");
  require(deserializeMosaixCommonTimeframe(rawBuffer(0)).activeLayerMask == 63,
          "legacy TF lost six-layer default");
  requireRejected([] { serializeMosaixCommonTimeframe({0, {}, 0}); }, "zero mask accepted");
  requireRejected([] { serializeMosaixCommonTimeframe({0, {}, 128}); }, "invalid mask accepted");
  for (unsigned n = 4; n <= 7; ++n) {
    const auto mask = static_cast<std::uint8_t>((1u << n) - 1);
    const MosaixTimeframe frame{12, {{static_cast<std::uint8_t>(n - 1), 0, 0, 0, 0}}, mask};
    require(deserializeMosaixCommonTimeframe(serializeMosaixCommonTimeframe(frame)) == frame,
            "variable-plane MXTF round trip mismatch");
  }
  requireRejected([] { serializeMosaixCommonTimeframe({0, {{3, 0, 0, 0, 0}}, 0x17}); },
                  "inactive hit accepted");
  MosaixTimeframe tf{0, {}};
  for (std::uint8_t layer = 0; layer < 6; ++layer) {
    tf.hits.push_back({layer, 11, 155, 443, 10u + layer});
  }
  tf.hits.push_back({0, 0, 0, 0, 0});
  tf.hits.push_back({0, 0, 0, 0, 1});
  tf.hits.push_back({0, 0, 0, 0, 1});
  tf.hits.push_back({5, 11, 155, 443, std::numeric_limits<std::uint32_t>::max()});
  const auto bytes = serializeMosaixCommonTimeframe(tf);
  require(deserializeMosaixCommonTimeframe(bytes) == tf, "six-layer round trip mismatch");
  const auto* wire = mosaix_fb::GetTimeframe(bytes.data());
  require(wire->timeframe_id() && *wire->timeframe_id() == tf.timeframeId &&
              wire->hits()->size() == tf.hits.size(),
          "wire timeframe mismatch");
  for (std::size_t i = 0; i < tf.hits.size(); ++i) {
    const auto* entry = wire->hits()->Get(i);
    const auto& hit = tf.hits[i];
    require(entry->layer() == hit.layer && entry->tile() == hit.tile &&
                entry->column() == hit.column && entry->row() == hit.row &&
                entry->window() == hit.window,
            "wire hit mismatch");
  }
  std::cout << "sample: " << tf.hits.size() << " hits, " << bytes.size() << " bytes\n";
  tf.timeframeId = 0x123456789abcdef0ULL;
  require(deserializeMosaixCommonTimeframe(serializeMosaixCommonTimeframe(tf)) == tf,
          "nonzero timeframe ID mismatch");

  for (const auto id : {std::uint64_t{0}, std::numeric_limits<std::uint64_t>::max()}) {
    const MosaixTimeframe empty{id, {}};
    require(deserializeMosaixCommonTimeframe(serializeMosaixCommonTimeframe(empty)) == empty,
            "empty timeframe or ID mismatch");
  }
}

void testCoordinates() {
  const std::vector<MosaixHit> invalid = {
      {6, 0, 0, 0, 0}, {0, 12, 0, 0, 0},
      {0, 0, 156, 0, 0}, {0, 0, 0, 444, 0}};
  for (const auto& hit : invalid) {
    requireRejected([&] { (void)serializeMosaixCommonTimeframe({0, {hit}}); },
                    "invalid input coordinate accepted");
    const auto bytes = rawBuffer(0, {mosaix_fb::Hit(
        hit.layer, hit.tile, hit.column, hit.row, hit.window)});
    requireRejected([&] { (void)deserializeMosaixCommonTimeframe(bytes); },
                    "invalid wire coordinate accepted");
  }
}

void testInvalidBuffers() {
  const auto missingId = rawBuffer(flatbuffers::nullopt);
  requireRejected([&] { (void)deserializeMosaixCommonTimeframe(missingId); },
                  "missing timeframe ID accepted");

  auto missingHits = serializeMosaixCommonTimeframe({0, {}});
  auto* table = flatbuffers::GetMutableRoot<flatbuffers::Table>(missingHits.data());
  auto* vtable = reinterpret_cast<std::uint8_t*>(table) -
                 flatbuffers::ReadScalar<flatbuffers::soffset_t>(table);
  flatbuffers::WriteScalar<flatbuffers::voffset_t>(vtable + mosaix_fb::Timeframe::VT_HITS, 0);
  requireRejected([&] { (void)deserializeMosaixCommonTimeframe(missingHits); },
                  "missing hit vector accepted");

  auto valid = serializeMosaixCommonTimeframe({42, {{0, 0, 0, 0, 0}}});
  auto truncated = valid;
  truncated.resize(truncated.size() / 2);
  requireRejected([&] { (void)deserializeMosaixCommonTimeframe(truncated); },
                  "truncated buffer accepted");
  auto corrupt = valid;
  corrupt[0] = 0xff;
  corrupt[1] = 0xff;
  corrupt[2] = 0xff;
  corrupt[3] = 0x7f;
  requireRejected([&] { (void)deserializeMosaixCommonTimeframe(corrupt); },
                  "corrupt root accepted");
  corrupt = valid;
  const auto* entries = mosaix_fb::GetTimeframe(valid.data())->hits();
  const auto offset = reinterpret_cast<const std::uint8_t*>(entries) - valid.data();
  flatbuffers::WriteScalar<std::uint32_t>(corrupt.data() + offset,
                                          std::numeric_limits<std::uint32_t>::max());
  requireRejected([&] { (void)deserializeMosaixCommonTimeframe(corrupt); },
                  "corrupt vector length accepted");
  requireRejected([&] { (void)deserializeMosaixCommonTimeframe({}); },
                  "empty buffer accepted");
  requireRejected([&] { (void)deserializeTimeframe(valid); },
                  "MXTF accepted as ETFB");

  podio::Frame frame;
  edm4hep::EventHeaderCollection headers;
  headers.create();
  frame.put(std::move(headers), "EventHeader");
  edm4eic::RawTrackerHitCollection hits;
  hits.create();
  frame.put(std::move(hits), "RawHits");
  const auto etfb = serializeTimeframe(frame, "events", 0).bytes;
  (void)deserializeTimeframe(etfb);
  requireRejected([&] { (void)deserializeMosaixCommonTimeframe(etfb); },
                  "ETFB accepted as MXTF");
}

} // namespace

int main() {
  try {
    testRoundTrip();
    testCoordinates();
    testInvalidBuffers();
    std::cout << "MOSAIX common timeframe tests passed\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "MOSAIX common timeframe test failed: " << error.what() << '\n';
    return 1;
  }
}
