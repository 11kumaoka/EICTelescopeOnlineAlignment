#include "TelescopeTimeframeSerialization.h"
#include "MosaixCellID.h"

#include "TelescopeTimeframe_generated.h"

#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <flatbuffers/flatbuffers.h>
#include <flatbuffers/verifier.h>

#include <nlohmann/json.hpp>
#include <algorithm>
#include <bit>
#include <cstring>
#include <limits>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace eic::telescope::streaming {
namespace {

namespace wire = eic::telescope::streaming::fb;

class CountingAllocator final : public flatbuffers::Allocator {
public:
  std::uint8_t* allocate(std::size_t size) override {
    ++m_stats.allocationCalls;
    m_stats.totalRequestedBytes += size;
    m_liveBytes += size;
    m_stats.peakLiveBytes = std::max(m_stats.peakLiveBytes, m_liveBytes);
    return new std::uint8_t[size];
  }

  void deallocate(std::uint8_t* pointer, std::size_t size) override {
    ++m_stats.deallocationCalls;
    if (size > m_liveBytes) {
      std::terminate();
    }
    m_liveBytes -= size;
    delete[] pointer;
  }

  BuilderAllocationStats stats() const { return m_stats; }

private:
  BuilderAllocationStats m_stats{};
  std::size_t m_liveBytes{};
};

[[noreturn]] void fail(const std::string& message) {
  throw std::runtime_error("Telescope timeframe serialization: " + message);
}

const wire::Timeframe* verifiedRoot(std::span<const std::uint8_t> bytes) {
  if (bytes.empty()) {
    fail("empty message");
  }
  flatbuffers::Verifier verifier(bytes.data(), bytes.size());
  if (!wire::VerifyTimeframeBuffer(verifier)) {
    fail("FlatBuffers verifier rejected the message");
  }
  const auto* root = wire::GetTimeframe(bytes.data());
  if (root == nullptr || (root->wire_schema_version() != kWireSchemaVersion &&
                          root->wire_schema_version() != kMosaixWireVersion)) {
    fail("unsupported wire schema version");
  }
  if ((root->wire_schema_version() == kMosaixWireVersion) != (root->mosaix_tf_json() != nullptr) ||
      (root->mosaix_tf_json() && root->mosaix_tf_json()->empty())) {
    fail("MOSAIX metadata and wire version disagree");
  }
  if (root->category() == nullptr || root->category()->empty()) {
    fail("missing PODIO category");
  }
  if (root->collections() == nullptr) {
    fail("missing collection vector");
  }
  return root;
}

std::uint32_t currentHeaderSchemaVersion() {
  return edm4hep::EventHeaderCollection{}.getSchemaVersion();
}

std::uint32_t currentRawHitSchemaVersion() {
  return edm4eic::RawTrackerHitCollection{}.getSchemaVersion();
}

TimeframeMetadata validateSemantics(const wire::Timeframe& root) {
  TimeframeMetadata metadata;
  if (root.mosaix_tf_json()) metadata.mosaixTF = root.mosaix_tf_json()->str();
  metadata.category = root.category()->str();
  metadata.sourceEntry = root.source_entry();
  std::set<std::string> names;
  std::size_t headerCollections = 0;
  std::size_t rawCollections = 0;

  for (flatbuffers::uoffset_t i = 0; i < root.collections()->size(); ++i) {
    const auto* collection = root.collections()->Get(i);
    if (collection == nullptr || collection->name() == nullptr ||
        collection->name()->empty() || collection->edm_type() == nullptr ||
        collection->edm_type()->empty()) {
      fail("invalid collection envelope");
    }
    const std::string name = collection->name()->str();
    if (!names.insert(name).second) {
      fail("duplicate collection name: " + name);
    }
    metadata.collectionNames.push_back(name);

    switch (collection->payload_type()) {
    case wire::CollectionPayload::EventHeaderPayload: {
      const auto* payload = collection->payload_as_EventHeaderPayload();
      if (payload == nullptr || payload->entries() == nullptr ||
          payload->entries()->size() != 1) {
        fail("EventHeader payload must contain exactly one object");
      }
      if (collection->edm_type()->string_view() !=
              edm4hep::EventHeaderCollection::typeName ||
          collection->podio_schema_version() != currentHeaderSchemaVersion()) {
        fail("EventHeader type or PODIO schema version mismatch");
      }
      ++headerCollections;
      ++metadata.eventHeaderObjects;
      break;
    }
    case wire::CollectionPayload::RawTrackerHitPayload: {
      const auto* payload = collection->payload_as_RawTrackerHitPayload();
      if (payload == nullptr || payload->entries() == nullptr) {
        fail("invalid RawTrackerHit payload");
      }
      if (collection->edm_type()->string_view() !=
              edm4eic::RawTrackerHitCollection::typeName ||
          collection->podio_schema_version() != currentRawHitSchemaVersion()) {
        fail("RawTrackerHit type or PODIO schema version mismatch");
      }
      ++rawCollections;
      metadata.rawTrackerHitObjects += payload->entries()->size();
      break;
    }
    default:
      fail("unsupported collection payload type");
    }
  }

  if (headerCollections != 1) {
    fail("timeframe must contain exactly one EventHeader collection");
  }
  if (rawCollections == 0) {
    fail("timeframe must contain at least one RawTrackerHit collection");
  }
  return metadata;
}

bool sameDoubleBits(double left, double right) {
  return std::bit_cast<std::uint64_t>(left) ==
         std::bit_cast<std::uint64_t>(right);
}

void requireSameNames(const podio::Frame& expected, const podio::Frame& actual) {
  auto expectedNames = expected.getAvailableCollections();
  auto actualNames = actual.getAvailableCollections();
  std::sort(expectedNames.begin(), expectedNames.end());
  std::sort(actualNames.begin(), actualNames.end());
  if (expectedNames != actualNames) {
    fail("collection names changed during round trip");
  }
}

} // namespace

static SerializedTimeframe encode(const podio::Frame& frame,
                                       std::string_view category,
                                       std::uint64_t sourceEntry, std::string_view mosaix) {
  if (category.empty()) {
    fail("PODIO category must not be empty");
  }
  if (!frame.getParameters().empty()) {
    fail("PODIO Frame GenericParameters are not supported by wire schema version 1");
  }

  CountingAllocator allocator;
  flatbuffers::FlatBufferBuilder builder(1024, &allocator, false);
  std::vector<flatbuffers::Offset<wire::Collection>> wireCollections;
  const auto collectionNames = frame.getAvailableCollections();
  wireCollections.reserve(collectionNames.size());
  std::size_t headerCollections = 0;
  std::size_t rawCollections = 0;

  for (const auto& name : collectionNames) {
    const auto* base = frame.get(name);
    if (base == nullptr) {
      fail("collection disappeared while serializing: " + name);
    }
    const auto nameOffset = builder.CreateString(name);
    const auto typeOffset = builder.CreateString(base->getTypeName());

    if (const auto* headers =
            dynamic_cast<const edm4hep::EventHeaderCollection*>(base)) {
      if (headers->size() != 1) {
        fail("EventHeader collection must contain exactly one object");
      }
      std::vector<flatbuffers::Offset<wire::EventHeaderEntry>> entries;
      entries.reserve(headers->size());
      for (const auto header : *headers) {
        std::vector<double> weights(header.weights_begin(), header.weights_end());
        const auto weightsOffset = builder.CreateVector(weights);
        entries.push_back(wire::CreateEventHeaderEntry(
            builder, header.getEventNumber(), header.getRunNumber(),
            header.getTimeStamp(),
            std::bit_cast<std::uint64_t>(header.getWeight()), weightsOffset));
      }
      const auto payload = wire::CreateEventHeaderPayload(
          builder, builder.CreateVector(entries));
      wireCollections.push_back(wire::CreateCollection(
          builder, nameOffset, typeOffset, base->getSchemaVersion(),
          wire::CollectionPayload::EventHeaderPayload, payload.Union()));
      ++headerCollections;
      continue;
    }

    if (const auto* hits =
            dynamic_cast<const edm4eic::RawTrackerHitCollection*>(base)) {
      std::vector<wire::RawTrackerHitEntry> entries;
      entries.reserve(hits->size());
      for (const auto hit : *hits) {
        entries.emplace_back(hit.getCellID(), hit.getCharge(),
                             hit.getTimeStamp());
      }
      const auto payload = wire::CreateRawTrackerHitPayload(
          builder, builder.CreateVectorOfStructs(entries));
      wireCollections.push_back(wire::CreateCollection(
          builder, nameOffset, typeOffset, base->getSchemaVersion(),
          wire::CollectionPayload::RawTrackerHitPayload, payload.Union()));
      ++rawCollections;
      continue;
    }

    fail("unsupported collection type " + std::string(base->getTypeName()) +
         " for collection " + name);
  }

  if (headerCollections != 1 || rawCollections == 0) {
    fail("source frame requires one EventHeader and one or more RawTrackerHit collections");
  }

  const auto root = wire::CreateTimeframe(
      builder, mosaix.empty() ? kWireSchemaVersion : kMosaixWireVersion,
      builder.CreateString(category), sourceEntry, builder.CreateVector(wireCollections),
      mosaix.empty() ? 0 : builder.CreateString(mosaix));
  wire::FinishTimeframeBuffer(builder, root);

  SerializedTimeframe result;
  result.bytes.assign(builder.GetBufferPointer(),
                      builder.GetBufferPointer() + builder.GetSize());
  result.builderAllocations = allocator.stats();
  result.metadata = inspectTimeframe(result.bytes);
  if (result.metadata.collectionNames != collectionNames) {
    fail("FlatBuffer collection order differs from the source frame order");
  }
  return result;
}

SerializedTimeframe serializeTimeframe(const podio::Frame& frame,
                                       std::string_view category,
                                       std::uint64_t sourceEntry) {
  return encode(frame, category, sourceEntry, {});
}

namespace {
using Json = nlohmann::json;
using Wide = unsigned __int128;

std::uint64_t natural(const Json& value, std::uint64_t limit = UINT64_MAX) {
  if (!value.is_number_unsigned() || value.get<std::uint64_t>() > limit)
    fail("invalid or unrepresentable MOSAIX integer");
  return value.get<std::uint64_t>();
}

// A raw timestamp is the lower bound in ps relative to the TF. The
// authoritative interval is always retained in the Frame parameter.
std::int32_t relativePs(const Json& start, std::uint64_t first, std::uint64_t last,
                        std::uint64_t hz) {
  if (!start.is_array() || start.size() != 2) fail("invalid window start");
  const Wide numerator = natural(start.at(0));
  const Wide denominator = natural(start.at(1));
  if (!denominator || numerator < first * denominator || numerator >= last * denominator)
    fail("window start outside owning TF");
  const Wide ps = (numerator - first * denominator) * 1000000000000ULL / (hz * denominator);
  return ps > INT32_MAX ? INT32_MIN : static_cast<std::int32_t>(ps);
}

void addMosaixHit(edm4eic::RawTrackerHitCollection& hits, const Json& row,
                  const std::string& source, std::uint64_t layer, std::int32_t time) {
  if (row.at("source_id") != source) fail("wrong hit layer");
  const auto cell = mosaixCellID(layer, natural(row.at("tile"), 11),
                                 natural(row.at("pixel_x"), 155),
                                 natural(row.at("pixel_z"), 443));
  auto hit = hits.create();
  hit.setCellID(cell);
  hit.setCharge(natural(row.at("signal"), INT32_MAX));
  hit.setTimeStamp(time);
}

podio::Frame projectDirectMxcr(const Json& doc, MosaixTimeframeInfo& info) {
  if (doc.at("time_basis") != "nominal_window") fail("invalid direct MXCR time basis");
  info.timeBasis = MosaixTimeframeInfo::TimeBasis::DirectNominalWindow;
  const auto& tf = doc.at("frame");
  info.index = natural(tf.at("index"));
  const auto& ids = tf.at("trigger_ids");
  if (!ids.is_array() || ids.size() != 2) fail("invalid direct MXCR Trigger pair");
  const auto firstId = natural(ids.at(0), UINT32_MAX);
  const auto nextId = natural(ids.at(1), UINT32_MAX);
  if (nextId != firstId + 1) fail("nonconsecutive direct MXCR Trigger pair");
  info.triggerIds = {firstId, nextId};
  const auto& publish = tf.at("publication");
  info.publication = publish.at("reason").get<std::string>();
  publish.at("pending_layers").get_to(info.unresolvedLayers);
  if ((info.publication != "grace" && info.publication != "timeout" && info.publication != "eos") ||
      (info.publication == "grace" && !info.unresolvedLayers.empty()))
    fail("invalid direct MXCR publication");
  const auto& layers = tf.at("layers");
  if (!layers.is_object() || layers.size() != 6) fail("invalid direct MXCR layers");

  podio::Frame frame;
  edm4hep::EventHeaderCollection headers;
  auto header = headers.create();
  header.setEventNumber(info.index);
  header.setRunNumber(natural(doc.at("run"), UINT32_MAX));
  header.setTimeStamp(0);
  header.setWeight(1.);
  frame.put(std::move(headers), "EventHeader");
  edm4eic::RawTrackerHitCollection hits;
  bool late = false;
  for (unsigned layer = 0; layer < 6; ++layer) {
    const auto source = "layer" + std::to_string(layer);
    const auto& data = layers.at(source);
    data.at("issues").get_to(info.layerIssues[layer]);
    const auto begin = natural(data.at("window_begin"));
    const auto end = natural(data.at("window_end"));
    const auto origin = natural(data.at("first_trigger_window"));
    const auto cycles = natural(data.at("sync_interval_cycles"), UINT32_MAX);
    const auto hz = natural(data.at("clock_hz"), UINT32_MAX);
    if (!cycles || !hz || end < begin || begin < origin || !data.at("windows").is_array())
      fail("invalid direct MXCR window range");
    auto previous = begin;
    for (const auto& window : data.at("windows")) {
      const auto absolute = natural(window.at("absolute_window"));
      const auto relative = natural(window.at("relative_window"));
      if (absolute < previous || absolute >= end || relative != absolute - origin ||
          Wide(relative) * cycles > UINT64_MAX)
        fail("invalid direct MXCR window coordinate");
      previous = absolute + 1;
      const MosaixTimeframeInfo::NominalWindow nominal{
          absolute, relative, {relative * cycles, hz}, {cycles, hz}};
      const auto& start = window.at("nominal_start_seconds");
      if (!start.is_array() || start.size() != 2 || natural(start.at(0)) != nominal.startSeconds.numerator ||
          natural(start.at(1)) != hz)
        fail("inconsistent direct MXCR nominal time");
      const Wide ps = Wide(absolute - begin) * cycles * 1000000000000ULL / hz;
      const auto time = ps > INT32_MAX ? INT32_MIN : static_cast<std::int32_t>(ps);
      for (const auto field : {"hits", "late_hits"}) {
        const auto& rows = window.at(field);
        if (!rows.is_array()) fail("invalid direct MXCR hits");
        for (const auto& row : rows) {
          addMosaixHit(hits, row, source, layer, time);
          const bool delayed = std::string_view(field) == "late_hits";
          info.hits.push_back({layer, natural(row.at("sequence")), {0, 1}, std::nullopt,
                               false, delayed, nominal});
          late |= delayed;
        }
      }
    }
  }
  const auto& occupancy = tf.at("occupancy");
  if (tf.at("has_late_data") != late ||
      (hits.size() ? occupancy != "nonempty" : (occupancy != "empty" && occupancy != "unknown")))
    fail("inconsistent direct MXCR summary");
  frame.put(std::move(hits), "MosaixRawHits");
  return frame;
}

podio::Frame project(std::string_view input, MosaixTimeframeInfo& info) {
  const auto doc = Json::parse(input);
  if (doc.at("schema") == "mosaix-parent-mxcr-v1") return projectDirectMxcr(doc, info);
  if (doc.at("schema") != "mosaix-parent-tf-v1") fail("unknown MOSAIX TF schema");
  const auto hz = natural(doc.at("board_hz"));
  const auto& tf = doc.at("frame");
  info.index = natural(tf.at("index"));
  const auto first = natural(tf.at("board_start_tick"));
  const auto last = natural(tf.at("board_end_tick"));
  const auto& layers = tf.at("layers");
  if (!hz || first >= last || !layers.is_object() || layers.size() != 6 ||
      tf.at("board").at("physics_triggers") != Json::array() ||
      !tf.at("board").at("issues").is_array() ||
      !tf.at("publication").at("missing_watermarks").is_array())
    fail("invalid MOSAIX parent metadata");
  info.boardHz = hz;
  info.start = first;
  info.end = last;
  const auto& publication = tf.at("publication");
  info.publication = publication.at("reason").get<std::string>();
  publication.at("missing_watermarks").get_to(info.missingWatermarks);
  if (publication.contains("unresolved_layers"))
    publication.at("unresolved_layers").get_to(info.unresolvedLayers);
  tf.at("board").at("issues").get_to(info.boardIssues);
  info.complete = tf.at("completeness") == "complete";
  if ((info.publication != "watermark" && info.publication != "timeout") ||
      (info.complete && (info.publication == "timeout" || !info.boardIssues.empty())) ||
      (info.publication == "watermark" && (!info.missingWatermarks.empty() || !info.unresolvedLayers.empty())))
    fail("inconsistent publication quality");
  const auto ns = Wide(first) * 1000000000 / hz;
  if (ns > UINT64_MAX) fail("EventHeader time overflow");
  podio::Frame frame;
  edm4hep::EventHeaderCollection headers;
  auto header = headers.create();
  header.setEventNumber(info.index);
  header.setRunNumber(natural(doc.at("run"), UINT32_MAX));
  header.setTimeStamp(static_cast<std::uint64_t>(ns));
  header.setWeight(1.);
  frame.put(std::move(headers), "EventHeader");
  edm4eic::RawTrackerHitCollection hits;
  bool late = false;
  for (std::uint64_t layer = 0; layer < 6; ++layer) {
    const auto source = "layer" + std::to_string(layer);
    const auto& data = layers.at(source);
    if (!data.at("issues").is_array() || !data.at("windows").is_array())
      fail("invalid layer diagnostics or windows");
    data.at("issues").get_to(info.layerIssues[layer]);
    if (info.complete && !info.layerIssues[layer].empty()) fail("complete TF has layer issues");
    for (const auto& window : data.at("windows")) {
      const auto time = relativePs(window.at("board_start_tick"), first, last, hz);
      const auto& end = window.at("board_end_tick");
      if (!end.is_null() && (!end.is_array() || end.size() != 2 || !natural(end.at(1)) ||
          Wide(natural(end.at(0))) * natural(window.at("board_start_tick").at(1)) <
          Wide(natural(window.at("board_start_tick").at(0))) * natural(end.at(1))))
        fail("invalid window end");
      const auto& start = window.at("board_start_tick");
      const MosaixTimeframeInfo::Tick lower{natural(start.at(0)), natural(start.at(1))};
      std::optional<MosaixTimeframeInfo::Tick> upper;
      if (!end.is_null()) upper = MosaixTimeframeInfo::Tick{natural(end.at(0)), natural(end.at(1))};
      const bool closed = window.at("status") == "closed";
      if ((!closed && window.at("status") != "incomplete") || (info.complete && (!closed || !upper)))
        fail("inconsistent window status");
      for (const auto field : {"hits", "late_hits"}) {
        const auto& rows = window.at(field);
        if (!rows.is_array()) fail("invalid window hits");
        for (const auto& row : rows) {
          addMosaixHit(hits, row, source, layer, time);
          const bool delayed = std::string_view(field) == "late_hits";
          info.hits.push_back({static_cast<unsigned>(layer), natural(row.at("sequence")),
                               lower, upper, closed, delayed, std::nullopt});
          late |= delayed;
        }
      }
    }
  }
  const auto& completeness = tf.at("completeness");
  if ((completeness != "complete" && completeness != "incomplete") ||
      tf.at("has_late_data") != late ||
      tf.at("occupancy") != (hits.size() ? "nonempty" : completeness == "complete" ? "empty" : "unknown"))
    fail("inconsistent MOSAIX TF summary");
  frame.put(std::move(hits), "MosaixRawHits");
  return frame;
}
} // namespace

SerializedTimeframe serializeMosaixTimeframe(std::string_view json) {
  MosaixTimeframeInfo info;
  auto frame = project(json, info);
  return encode(frame, "events", info.index, json);
}

TimeframeMetadata inspectTimeframe(std::span<const std::uint8_t> bytes) {
  const auto* root = verifiedRoot(bytes);
  return validateSemantics(*root);
}

DecodedTimeframe deserializeTimeframe(std::span<const std::uint8_t> bytes) {
  const auto* root = verifiedRoot(bytes);
  auto metadata = validateSemantics(*root);
  podio::Frame frame;

  for (flatbuffers::uoffset_t i = 0; i < root->collections()->size(); ++i) {
    const auto* collection = root->collections()->Get(i);
    const std::string name = collection->name()->str();
    switch (collection->payload_type()) {
    case wire::CollectionPayload::EventHeaderPayload: {
      edm4hep::EventHeaderCollection headers;
      const auto* entries = collection->payload_as_EventHeaderPayload()->entries();
      for (flatbuffers::uoffset_t j = 0; j < entries->size(); ++j) {
        const auto* entry = entries->Get(j);
        auto header = headers.create();
        header.setEventNumber(entry->event_number());
        header.setRunNumber(entry->run_number());
        header.setTimeStamp(entry->time_stamp());
        header.setWeight(std::bit_cast<double>(entry->weight_bits()));
        if (entry->weights() != nullptr) {
          for (const double weight : *entry->weights()) {
            header.addToWeights(weight);
          }
        }
      }
      frame.put(std::move(headers), name);
      break;
    }
    case wire::CollectionPayload::RawTrackerHitPayload: {
      edm4eic::RawTrackerHitCollection hits;
      const auto* entries = collection->payload_as_RawTrackerHitPayload()->entries();
      for (flatbuffers::uoffset_t j = 0; j < entries->size(); ++j) {
        const auto* entry = entries->Get(j);
        auto hit = hits.create();
        hit.setCellID(entry->cell_id());
        hit.setCharge(entry->charge());
        hit.setTimeStamp(entry->time_stamp());
      }
      frame.put(std::move(hits), name);
      break;
    }
    default:
      fail("unsupported collection payload during materialization");
    }
  }

  std::optional<MosaixTimeframeInfo> parent;
  if (!metadata.mosaixTF.empty()) {
    auto expected = project(metadata.mosaixTF, parent.emplace());
    if (metadata.category != "events" || metadata.sourceEntry != parent->index)
      fail("MOSAIX parent identity mismatch");
    requireEquivalentFrames(expected, frame);
    frame.putParameter("MosaixTimeframe", metadata.mosaixTF);
  }
  return {std::move(frame), std::move(metadata), std::move(parent)};
}

void requireEquivalentFrames(const podio::Frame& expected,
                             const podio::Frame& actual) {
  requireSameNames(expected, actual);
  std::size_t headerCollections = 0;
  std::size_t rawCollections = 0;

  for (const auto& name : expected.getAvailableCollections()) {
    const auto* expectedBase = expected.get(name);
    const auto* actualBase = actual.get(name);
    if (expectedBase == nullptr || actualBase == nullptr ||
        expectedBase->getTypeName() != actualBase->getTypeName() ||
        expectedBase->getSchemaVersion() != actualBase->getSchemaVersion()) {
      fail("collection type/schema changed: " + name);
    }

    if (const auto* expectedHeaders =
            dynamic_cast<const edm4hep::EventHeaderCollection*>(expectedBase)) {
      const auto* actualHeaders =
          dynamic_cast<const edm4hep::EventHeaderCollection*>(actualBase);
      if (actualHeaders == nullptr ||
          expectedHeaders->size() != actualHeaders->size()) {
        fail("EventHeader collection size changed: " + name);
      }
      for (std::size_t i = 0; i < expectedHeaders->size(); ++i) {
        const auto left = (*expectedHeaders)[i];
        const auto right = (*actualHeaders)[i];
        if (left.getEventNumber() != right.getEventNumber() ||
            left.getRunNumber() != right.getRunNumber() ||
            left.getTimeStamp() != right.getTimeStamp() ||
            !sameDoubleBits(left.getWeight(), right.getWeight()) ||
            left.weights_size() != right.weights_size()) {
          fail("EventHeader scalar metadata changed: " + name);
        }
        for (std::size_t j = 0; j < left.weights_size(); ++j) {
          if (!sameDoubleBits(left.getWeights(j), right.getWeights(j))) {
            fail("EventHeader weights changed: " + name);
          }
        }
      }
      ++headerCollections;
      continue;
    }

    if (const auto* expectedHits =
            dynamic_cast<const edm4eic::RawTrackerHitCollection*>(expectedBase)) {
      const auto* actualHits =
          dynamic_cast<const edm4eic::RawTrackerHitCollection*>(actualBase);
      if (actualHits == nullptr || expectedHits->size() != actualHits->size()) {
        fail("RawTrackerHit collection size changed: " + name);
      }
      for (std::size_t i = 0; i < expectedHits->size(); ++i) {
        const auto left = (*expectedHits)[i];
        const auto right = (*actualHits)[i];
        if (left.getCellID() != right.getCellID() ||
            left.getCharge() != right.getCharge() ||
            left.getTimeStamp() != right.getTimeStamp()) {
          fail("RawTrackerHit value or ordering changed: " + name);
        }
      }
      ++rawCollections;
      continue;
    }

    fail("unsupported collection in equivalence check: " + name);
  }

  if (headerCollections != 1 || rawCollections == 0) {
    fail("equivalence check did not find the required collections");
  }
}

} // namespace eic::telescope::streaming
