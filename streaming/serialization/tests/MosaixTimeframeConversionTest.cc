#include "MosaixTimeframeConversion.h"
#include "MosaixTimeframeSerialization.h"

#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>

#include <array>
#include <cstdint>
#include <iostream>
#include <limits>
#include <stdexcept>

namespace {
using namespace eic::telescope::streaming;

void require(bool condition, const char* message) {
  if (!condition) throw std::runtime_error(message);
}

template <typename F> void reject(F&& operation, const char* message) {
  try { operation(); } catch (const std::runtime_error&) { return; }
  throw std::runtime_error(message);
}

void checkConversion() {
  constexpr std::array<std::uint64_t, 6> cells{
      0x12c14008200c9ULL, 0x12d15018208c9ULL, 0x12e16028210c9ULL,
      0x12f17038218c9ULL, 0x13018048220c9ULL, 0x13119058228c9ULL};
  constexpr std::array<std::uint32_t, 6> windows{
      0, 1, 2, 42, 43, std::numeric_limits<std::uint32_t>::max()};
  MosaixTimeframe input{0xfedcba9876543210ULL, {}};
  for (std::uint8_t i = 0; i < 6; ++i)
    input.hits.push_back({i, std::uint8_t(i * 2), std::uint16_t(20 + i),
                          std::uint16_t(300 + i), windows[i]});
  input.hits.push_back(input.hits[1]);
  const auto bytes = serializeMosaixCommonTimeframe(input);
  const auto converted = convertMosaixTimeframe(bytes, {.runNumber = 42});
  const auto& header = converted.frame.get<edm4hep::EventHeaderCollection>("EventHeader").at(0);
  const auto& hits = converted.frame.get<edm4eic::RawTrackerHitCollection>("MosaixRawHits");
  const auto& info = converted.info;
  require(header.getEventNumber() == input.timeframeId && header.getRunNumber() == 42 &&
          header.getTimeStamp() == 0 && header.getWeight() == 1, "wrong EventHeader");
  require(info.index == input.timeframeId &&
          info.timeBasis == MosaixTimeframeInfo::TimeBasis::TfRelativeWindow &&
          !info.triggerIds && info.boardHz == 0, "wrong TF identity or time basis");
  require(hits.size() == input.hits.size() && info.hits.size() == hits.size(), "hit count mismatch");
  for (std::size_t i = 0; i < hits.size(); ++i) {
    const auto index = i == 6 ? 1 : i;
    const auto& hitInfo = info.hits[i];
    require(hits[i].getCellID() == cells[index] && hits[i].getCharge() == 1,
            "CellID or charge mismatch");
    const auto expected = index < 4 ? std::int32_t(std::uint64_t(windows[index]) * 50'000'000)
                                    : std::numeric_limits<std::int32_t>::min();
    require(hits[i].getTimeStamp() == expected, "ps overflow or timestamp mismatch");
    require(hitInfo.layer == input.hits[i].layer && !hitInfo.sequence && hitInfo.nominal &&
            !hitInfo.nominal->absoluteWindow &&
            hitInfo.nominal->relativeWindow == input.hits[i].window &&
            hitInfo.nominal->startSeconds.numerator ==
                std::uint64_t(input.hits[i].window) * 50'000'000 &&
            hitInfo.nominal->startSeconds.denominator == 1'000'000'000'000ULL &&
            hitInfo.nominal->durationSeconds.numerator == 50'000'000 &&
            hitInfo.nominal->durationSeconds.denominator == 1'000'000'000'000ULL,
            "ordered nominal timing metadata mismatch");
  }
  const auto custom = convertMosaixTimeframe(bytes, {.runNumber = 7, .integrationWindowPs = 25'000'000});
  require(custom.frame.get<edm4eic::RawTrackerHitCollection>("MosaixRawHits").at(2).getTimeStamp()
              == 50'000'000 &&
          custom.info.hits.at(2).nominal->durationSeconds.numerator == 25'000'000,
          "configurable window width ignored");
  reject([&] { (void)convertMosaixTimeframe(bytes, {.integrationWindowPs = 0}); },
         "zero window width accepted");
  constexpr auto maxWidth = std::numeric_limits<std::uint64_t>::max() /
                            std::numeric_limits<std::uint32_t>::max();
  const auto widest = convertMosaixTimeframe(bytes, {.integrationWindowPs = maxWidth});
  require(widest.info.hits.at(5).nominal->startSeconds.numerator ==
              std::numeric_limits<std::uint64_t>::max(), "maximum exact time lost");
  reject([&] { (void)convertMosaixTimeframe(bytes, {
      .integrationWindowPs = maxWidth + 1}); },
      "unrepresentable window width accepted");
  reject([&] { (void)convertMosaixTimeframe({}); }, "invalid wire accepted");

  const auto empty = convertMosaixTimeframe(serializeMosaixCommonTimeframe({0, {}}));
  require(empty.frame.get<edm4hep::EventHeaderCollection>("EventHeader").at(0).getEventNumber() == 0 &&
          empty.frame.get<edm4eic::RawTrackerHitCollection>("MosaixRawHits").empty() &&
          empty.info.hits.empty() && !empty.info.triggerIds, "empty TF mismatch");
}
} // namespace

int main() {
  try {
    checkConversion();
    std::cout << "MXTF collection conversion passed\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "MXTF collection conversion failed: " << error.what() << '\n';
    return 1;
  }
}
