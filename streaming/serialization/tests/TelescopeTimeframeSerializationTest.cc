#include "TelescopeTimeframeSerialization.h"

#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <podio/Frame.h>

#include <algorithm>
#include <nlohmann/json.hpp>
#include <cstdint>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <tuple>
#include <vector>

namespace {

podio::Frame fixture() {
  podio::Frame frame;
  edm4hep::EventHeaderCollection headers;
  auto header = headers.create();
  header.setEventNumber(std::numeric_limits<std::uint64_t>::max() - 7);
  header.setRunNumber(std::numeric_limits<std::uint32_t>::max() - 3);
  header.setTimeStamp(0xfedcba9876543210ULL);
  header.setWeight(-0.0);
  for (const double weight : {0.125, -0.0, 2.25}) {
    header.addToWeights(weight);
  }
  frame.put(std::move(headers), "EventHeader");

  edm4eic::RawTrackerHitCollection telescope;
  for (const auto values :
       std::vector<std::tuple<std::uint64_t, std::int32_t, std::int32_t>>{
           {0, std::numeric_limits<std::int32_t>::min(), -1},
           {std::numeric_limits<std::uint64_t>::max(),
            std::numeric_limits<std::int32_t>::max(),
            std::numeric_limits<std::int32_t>::min()},
           {0x0123456789abcdefULL, 0, std::numeric_limits<std::int32_t>::max()}}) {
    auto hit = telescope.create();
    hit.setCellID(std::get<0>(values));
    hit.setCharge(std::get<1>(values));
    hit.setTimeStamp(std::get<2>(values));
  }
  frame.put(std::move(telescope), "TelescopeChannels");

  edm4eic::RawTrackerHitCollection timing;
  auto timingHit = timing.create();
  timingHit.setCellID(42);
  timingHit.setCharge(-17);
  timingHit.setTimeStamp(23);
  frame.put(std::move(timing), "TimingRawHits");
  return frame;
}

void checkParent() {
  using namespace eic::telescope::streaming;
  using Json = nlohmann::json;
  Json layers = Json::object();
  for (int i = 0; i < 6; ++i)
    layers["layer" + std::to_string(i)] = {{"issues", Json::array()}, {"windows", Json::array()}};
  const Json hit = {{"source_id", "layer5"}, {"sequence", 42}, {"tile", 11}, {"pixel_x", 155},
                    {"pixel_z", 443}, {"signal", 71}};
  layers["layer5"]["windows"].push_back({
      {"status", "closed"}, {"board_start_tick", {301, 3}}, {"board_end_tick", {612, 3}},
      {"hits", Json::array({hit})}, {"late_hits", Json::array({hit})}});
  layers["layer2"]["issues"].push_back("missing_periodic_marker");
  Json tf = {{"index", 1}, {"board_start_tick", 100}, {"board_end_tick", 200},
             {"board", {{"physics_triggers", Json::array()}, {"issues", Json::array()}}},
             {"publication", {{"reason", "timeout"}, {"missing_watermarks", {"layer2"}}}},
             {"completeness", "incomplete"}, {"has_late_data", true},
             {"occupancy", "nonempty"}, {"layers", layers}};
  Json doc = {{"schema", "mosaix-parent-tf-v1"}, {"board_hz", 100000000},
              {"run", 42}, {"frame", tf}};
  auto serialized = serializeMosaixTimeframe(doc.dump());
  auto decoded = deserializeTimeframe(serialized.bytes);
  const auto& hits = decoded.frame.get<edm4eic::RawTrackerHitCollection>("MosaixRawHits");
  if (!decoded.parent || decoded.parent->hits.size() != 2 ||
      decoded.parent->timeBasis != MosaixTimeframeInfo::TimeBasis::BoardTicks ||
      !decoded.parent->hits[1].late || decoded.parent->hits[1].end->numerator != 612 ||
      decoded.parent->hits[1].start.denominator != 3 || decoded.parent->complete ||
      decoded.frame.getParameter<std::string>("MosaixTimeframe").value() != doc.dump() ||
      hits.size() != 2 || hits[1].getTimeStamp() != 3333 || hits[1].getCharge() != 71)
    throw std::runtime_error("changed late hit, rational bounds or diagnostics");
  // Keep a valid FlatBuffer but change the metadata's charge independently.
  const std::string needle = "\"signal\":71";
  auto pos = std::search(serialized.bytes.begin(), serialized.bytes.end(), needle.begin(), needle.end());
  if (pos == serialized.bytes.end()) throw std::runtime_error("missing parent metadata");
  pos[needle.size()-1] = '2';
  try {
    (void)deserializeTimeframe(serialized.bytes);
  } catch (const std::runtime_error&) {
    return;
  }
  throw std::runtime_error("metadata/collection disagreement accepted");
}

void checkDirectMxcrParent() {
  using namespace eic::telescope::streaming;
  using Json = nlohmann::json;
  Json layers = Json::object();
  for (int i = 0; i < 6; ++i)
    layers["layer" + std::to_string(i)] = {
      {"clock_hz", 40000000}, {"sync_interval_cycles", 2000}, {"window_begin", 65535},
      {"window_end", 65537}, {"first_trigger_window", 65534}, {"issues", Json::array()},
      {"windows", Json::array()}};
  const Json hit = {{"source_id", "layer1"}, {"sequence", 42}, {"tile", 11}, {"pixel_x", 155},
                    {"pixel_z", 443}, {"signal", 1}};
  auto& windows = layers["layer1"]["windows"];
  windows.push_back({{"absolute_window", 65536}, {"relative_window", 2},
                     {"nominal_start_seconds", {4000, 40000000}},
                     {"hits", Json::array()}, {"late_hits", Json::array({hit})}});
  Json doc = {{"schema", "mosaix-parent-mxcr-v1"}, {"time_basis", "nominal_window"}, {"run", 42},
              {"frame", {{"index", 0}, {"trigger_ids", {8, 9}}, {"layers", layers},
                         {"publication", {{"reason", "grace"}, {"pending_layers", Json::array()}}},
                         {"occupancy", "nonempty"}, {"has_late_data", true}}}};
  const auto wire = serializeMosaixTimeframe(doc.dump());
  const auto decoded = deserializeTimeframe(wire.bytes);
  const auto& hits = decoded.frame.get<edm4eic::RawTrackerHitCollection>("MosaixRawHits");
  const auto& headers = decoded.frame.get<edm4hep::EventHeaderCollection>("EventHeader");
  const auto& info = decoded.parent.value();
  const auto& nominal = info.hits.at(0).nominal.value();
  if (hits.size() != 1 || hits[0].getTimeStamp() != 50000000 || headers[0].getTimeStamp() != 0 ||
      info.timeBasis != MosaixTimeframeInfo::TimeBasis::DirectNominalWindow ||
      info.boardHz || info.triggerIds.value() != std::array<std::uint64_t, 2>{8, 9} ||
      !info.hits.at(0).late || nominal.absoluteWindow != 65536 || nominal.relativeWindow != 2 ||
      nominal.startSeconds.numerator != 4000 || nominal.durationSeconds.numerator != 2000 ||
      nominal.startSeconds.denominator != 40000000)
    throw std::runtime_error("direct MXCR coordinates lost on round trip");
  doc["frame"]["layers"]["layer1"]["windows"][0]["relative_window"] = 1;
  try {
    (void)serializeMosaixTimeframe(doc.dump());
  } catch (const std::runtime_error&) {
    return;
  }
  throw std::runtime_error("inconsistent direct MXCR nominal window accepted");
}

} // namespace

int main() {
  try {
    checkParent();
    checkDirectMxcrParent();
    auto source = fixture();
    const auto expectedOrder = source.getAvailableCollections();
    auto serialized = eic::telescope::streaming::serializeTimeframe(
        source, "events", 19);
    if (serialized.bytes.empty() ||
        serialized.builderAllocations.allocationCalls == 0 ||
        serialized.metadata.collectionNames != expectedOrder ||
        serialized.metadata.eventHeaderObjects != 1 ||
        serialized.metadata.rawTrackerHitObjects != 4) {
      throw std::runtime_error("serialization metadata mismatch");
    }
    auto decoded = eic::telescope::streaming::deserializeTimeframe(serialized.bytes);
    eic::telescope::streaming::requireEquivalentFrames(source, decoded.frame);

    auto truncated = serialized.bytes;
    truncated.resize(truncated.size() / 2);
    bool refused = false;
    try {
      (void)eic::telescope::streaming::deserializeTimeframe(truncated);
    } catch (const std::runtime_error&) {
      refused = true;
    }
    if (!refused) {
      throw std::runtime_error("truncated message was accepted");
    }

    auto parameterized = fixture();
    parameterized.putParameter("unsupported-metadata", 7);
    refused = false;
    try {
      (void)eic::telescope::streaming::serializeTimeframe(
          parameterized, "events", 19);
    } catch (const std::runtime_error&) {
      refused = true;
    }
    if (!refused) {
      throw std::runtime_error("unsupported Frame GenericParameters were ignored");
    }

    std::cout << "FlatBuffers単体往復テストに成功しました\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "FlatBuffers単体往復テストに失敗しました: " << error.what()
              << '\n';
    return 1;
  }
}
