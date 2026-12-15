#include "MilleCollector.h"

#include "MilleTrackRecordSerialization.h"
#include "TelescopeZmqTransport.h"

#include <Mille/IMilleReader.h>
#include <Mille/MilleFactory.h>
#include <Mille/MilleRecord.h>

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <iomanip>
#include <limits>
#include <memory>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <tuple>
#include <unistd.h>
#include <utility>
#include <vector>

namespace eic::telescope::streaming::mille {
namespace {

static_assert(sizeof(int) == 4);
static_assert(sizeof(float) == 4);
static_assert(sizeof(double) == 8);
static_assert(std::numeric_limits<float>::is_iec559);
static_assert(std::numeric_limits<double>::is_iec559);

[[noreturn]] void fail(const std::string &message) {
  throw std::runtime_error("Mille Collector: " + message);
}

class BufferReader final : public Mille::IMilleReader {
public:
  explicit BufferReader(const Mille::MilleBuffer &buffer) : m_buffer(buffer) {}

  bool open(const std::string &) override { return true; }
  void close() override {}
  void reset() override { m_consumed = false; }
  void rewindEntry() override { m_consumed = false; }
  void skipEntry() override { m_consumed = true; }

  std::pair<int, int> readToBuffer(double *doubles, float *floats,
                                   int *integers, int capacity) override {
    if (m_consumed) {
      return {0, 0};
    }
    if (!doubles || !floats || !integers || capacity < 0) {
      return {0, -1};
    }
    const auto size = m_buffer.intBuffer.size();
    if (size > static_cast<std::size_t>(std::numeric_limits<int>::max())) {
      return {0, -4};
    }
    if (static_cast<std::size_t>(capacity) < size) {
      return {static_cast<int>(size), -4};
    }
    std::copy(m_buffer.intBuffer.begin(), m_buffer.intBuffer.end(), integers);
    if (m_buffer.doublePrecision) {
      std::copy(m_buffer.doubleBuffer.begin(), m_buffer.doubleBuffer.end(),
                doubles);
    } else {
      std::copy(m_buffer.floatBuffer.begin(), m_buffer.floatBuffer.end(),
                floats);
    }
    m_consumed = true;
    return {static_cast<int>(size), m_buffer.doublePrecision ? 8 : 4};
  }

private:
  const Mille::MilleBuffer &m_buffer;
  bool m_consumed{};
};

void fsyncFile(const std::filesystem::path &path) {
  const int descriptor = ::open(path.c_str(), O_RDONLY);
  if (descriptor < 0) {
    fail("cannot open for fsync: " + path.string() + ": " +
         std::strerror(errno));
  }
  const int result = ::fsync(descriptor);
  const int saved = errno;
  ::close(descriptor);
  if (result != 0) {
    fail("fsync failed: " + path.string() + ": " + std::strerror(saved));
  }
}

void fsyncDirectory(const std::filesystem::path &directory) {
  const int descriptor = ::open(directory.c_str(), O_RDONLY);
  if (descriptor < 0) {
    fail("cannot open output directory for fsync");
  }
  const int result = ::fsync(descriptor);
  const int saved = errno;
  ::close(descriptor);
  if (result != 0) {
    fail("output directory fsync failed: " + std::string(std::strerror(saved)));
  }
}

void reserveNew(const std::filesystem::path &path) {
  const int descriptor =
      ::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0644);
  if (descriptor < 0) {
    fail("path must be new: " + path.string());
  }
  ::close(descriptor);
}

void publishExclusive(const std::filesystem::path &temporary,
                      const std::filesystem::path &finalPath) {
  std::error_code error;
  std::filesystem::create_hard_link(temporary, finalPath, error);
  if (error) {
    fail("exclusive publication failed for " + finalPath.string() + ": " +
         error.message());
  }
  fsyncDirectory(finalPath.parent_path());
  std::filesystem::remove(temporary, error);
  if (error) {
    fail("cannot remove published temporary file: " + error.message());
  }
}

std::filesystem::path partialPath(const std::filesystem::path &finalPath) {
  return finalPath.parent_path() /
         (finalPath.stem().string() + ".partial-" +
          std::to_string(::getpid()) + finalPath.extension().string());
}

void publishJson(const std::filesystem::path &finalPath,
                 const nlohmann::json &value) {
  if (std::filesystem::exists(finalPath)) {
    fail("JSON publication path must be new: " + finalPath.string());
  }
  const auto temporary = partialPath(finalPath);
  reserveNew(temporary);
  {
    std::ofstream output(temporary,
                         std::ios::out | std::ios::trunc | std::ios::binary);
    output << value.dump(2) << '\n';
    output.flush();
    if (!output) {
      fail("JSON publication write failed: " + finalPath.string());
    }
  }
  fsyncFile(temporary);
  publishExclusive(temporary, finalPath);
}

bool validIdentity(const std::string &value) {
  return value.size() == 64 &&
         std::all_of(value.begin(), value.end(), [](unsigned char character) {
           return (character >= '0' && character <= '9') ||
                  (character >= 'a' && character <= 'f');
         });
}

std::string batchStem(std::size_t sequence) {
  std::ostringstream value;
  value << "batch-" << std::setw(6) << std::setfill('0') << sequence;
  return value.str();
}

std::size_t verifyOfficialFile(const std::filesystem::path &path,
                               bool expectedDouble) {
  auto reader = Mille::spawnMilleReader(path.string());
  if (!reader || !reader->open(path.string())) {
    fail("official Mille reader could not open the collected output");
  }
  Mille::MilleBuffer buffer;
  buffer.resize(5000, true);
  std::size_t records = 0;
  for (;;) {
    auto [size, status] = reader->readToBuffer(buffer);
    if (status == -4) {
      buffer.resize(static_cast<std::size_t>(size), true);
      reader->rewindEntry();
      std::tie(size, status) = reader->readToBuffer(buffer);
    }
    if (status == 0) {
      break;
    }
    if (status < 0 || size <= 0 || (status == 8) != expectedDouble) {
      fail("official reader rejected the collected Mille binary");
    }
    ++records;
  }
  reader->close();
  return records;
}

} // namespace

std::size_t inspectMilleFile(const std::filesystem::path& path, bool doublePrecision) {
  return verifyOfficialFile(path, doublePrecision);
}

const char *dataReusePolicyName(DataReusePolicy policy) {
  switch (policy) {
  case DataReusePolicy::disjointAcceptedTracks:
    return "disjoint_accepted_tracks";
  case DataReusePolicy::replayFrozenEventsAcrossGeometry:
    return "replay_frozen_events_across_geometry";
  }
  fail("unsupported data reuse policy");
}

DataReusePolicy parseDataReusePolicy(const std::string &name) {
  if (name == "disjoint_accepted_tracks") {
    return DataReusePolicy::disjointAcceptedTracks;
  }
  if (name == "replay_frozen_events_across_geometry") {
    return DataReusePolicy::replayFrozenEventsAcrossGeometry;
  }
  fail("unsupported data reuse policy: " + name);
}

CollectorResult collectMilleRecords(transport::TimeframeReceiver &receiver,
                                    const CollectorConfig &config) {
  if (config.expectedRecords == 0 || config.outputPath.empty() ||
      config.reportPath.empty()) {
    fail("expected record count and output paths are required");
  }
  if (config.maximumConsecutiveTimeouts < 0) {
    fail("maximum consecutive timeouts cannot be negative");
  }
  if (config.outputPath.parent_path() != config.reportPath.parent_path()) {
    fail("output and report must share one publication directory");
  }
  if (std::filesystem::exists(config.outputPath) ||
      std::filesystem::exists(config.reportPath)) {
    fail("final output/report must not already exist");
  }
  const auto suffix = ".partial-" + std::to_string(::getpid());
  const auto partialOutput = config.outputPath.parent_path() /
      (config.outputPath.stem().string() + suffix +
       config.outputPath.extension().string());
  const auto partialReport = config.reportPath.parent_path() /
      (config.reportPath.stem().string() + suffix +
       config.reportPath.extension().string());
  reserveNew(partialOutput);

  std::unique_ptr<Mille::MilleRecord> writer;
  bool precisionSet = false;
  bool doublePrecision = false;
  std::uintmax_t expectedBytes = 0;
  std::uint64_t streamId = 0;
  std::size_t records = 0;
  std::size_t scalarMeasurements = 0;
  std::size_t payloadBytes = 0;
  std::set<std::pair<std::uint64_t, std::uint64_t>> eventIdentities;
  nlohmann::json events = nlohmann::json::array();
  int consecutiveTimeouts = 0;

  for (;;) {
    transport::ReceivedStreamMessage message;
    try {
      message = receiver.receiveNext();
      consecutiveTimeouts = 0;
    } catch (const transport::TransportTimeout &) {
      if (config.maximumConsecutiveTimeouts != 0 &&
          ++consecutiveTimeouts >= config.maximumConsecutiveTimeouts) {
        fail("DATA/EOS idle deadline expired");
      }
      continue;
    }
    if (message.kind == transport::StreamMessageKind::endOfStream) {
      if (streamId == 0) {
        streamId = message.streamId;
      }
      if (message.streamId != streamId ||
          message.sequence != config.expectedRecords ||
          records != config.expectedRecords) {
        fail("EOS stream/sequence or exact record count is invalid");
      }
      if (!writer) {
        fail("stream contains no Mille records");
      }
      writer->flushOutputFile();
      writer.reset();
      if (std::filesystem::file_size(partialOutput) != expectedBytes) {
        fail("collected output size differs from canonical record sizes");
      }
      fsyncFile(partialOutput);
      if (verifyOfficialFile(partialOutput, doublePrecision) != records) {
        fail("official reader record count differs after collection");
      }
      publishExclusive(partialOutput, config.outputPath);

      nlohmann::json report = {
          {"schema", "telescope-mille-collector-report-v1"},
          {"passed", true},
          {"error", nullptr},
          {"protocol_version", 3},
          {"stream_id", streamId},
          {"records", records},
          {"records_received", records},
          {"records_written", records},
          {"expected_records", config.expectedRecords},
          {"eos_sequence", message.sequence},
          {"scalar_measurements", scalarMeasurements},
          {"payload_bytes", payloadBytes},
          {"output_bytes", expectedBytes},
          {"partial_path", partialOutput.string()},
          {"final_path", config.outputPath.string()},
          {"published", true},
          {"double_precision", doublePrecision},
          {"model_id", config.modelId},
          {"configuration_id", config.configurationId},
          {"geometry_id", config.geometryId},
          {"events", events}};
      reserveNew(partialReport);
      {
        std::ofstream output(partialReport,
                             std::ios::out | std::ios::trunc | std::ios::binary);
        output << report.dump(2) << '\n';
        output.flush();
        if (!output) {
          fail("collector report write failed");
        }
      }
      fsyncFile(partialReport);
      publishExclusive(partialReport, config.reportPath);
      receiver.acknowledgeLast();
      return {streamId, records, scalarMeasurements, expectedBytes};
    }

    if (message.encoding != transport::PayloadEncoding::milleRecordFlatBuffer) {
      fail("DATA payload is not an EMIL Mille record");
    }
    if (records >= config.expectedRecords) {
      fail("received more records than configured");
    }
    auto decoded = deserializeTrackRecord(message.payload);
    payloadBytes += message.payload.size();
    const auto &metadata = decoded.metadata;
    if (metadata.streamId != message.streamId ||
        metadata.sequence != message.sequence ||
        metadata.sequence != records) {
      fail("transport and FlatBuffers stream sequence differ");
    }
    if (records == 0) {
      streamId = message.streamId;
      doublePrecision = decoded.buffer.doublePrecision;
      precisionSet = true;
      writer = Mille::spawnMilleRecord(partialOutput, doublePrecision, false);
      if (!writer) {
        fail("cannot create official temporary Mille writer");
      }
    }
    if (!precisionSet || decoded.buffer.doublePrecision != doublePrecision ||
        message.streamId != streamId || metadata.modelId != config.modelId ||
        metadata.configurationId != config.configurationId ||
        metadata.geometryId != config.geometryId) {
      fail("record precision, stream, or scientific identity changed");
    }
    const auto identity =
        std::make_pair(metadata.runNumber, metadata.eventNumber);
    if (!eventIdentities.insert(identity).second) {
      fail("duplicate run/event identity");
    }
    BufferReader source(decoded.buffer);
    if (!writer->copyRecord(source)) {
      fail("official Mille copyRecord rejected a received record");
    }
    writer->writeRecord();
    writer->flushOutputFile();
    const auto entries = decoded.buffer.intBuffer.size();
    expectedBytes += sizeof(std::int32_t) +
                     entries * (doublePrecision ? sizeof(double)
                                                : sizeof(float)) +
                     entries * sizeof(std::int32_t);
    if (std::filesystem::file_size(partialOutput) != expectedBytes) {
      fail("temporary output did not reach the canonical flushed size");
    }
    fsyncFile(partialOutput);
    ++records;
    scalarMeasurements += metadata.scalarMeasurements;
    events.push_back({{"sequence", metadata.sequence},
                      {"run_number", metadata.runNumber},
                      {"event_number", metadata.eventNumber},
                      {"scalar_measurements", metadata.scalarMeasurements}});
    receiver.acknowledgeLast();
  }
}

BatchCollectorResult
collectMilleBatches(transport::TimeframeReceiver &receiver,
                    const BatchCollectorConfig &config) {
  if (config.acceptedTracksPerBatch == 0 || config.outputDirectory.empty() ||
      config.sessionReportPath.empty()) {
    fail("batch size, output directory, and session report are required");
  }
  if (!std::filesystem::is_directory(config.outputDirectory) ||
      config.sessionReportPath.parent_path() != config.outputDirectory) {
    fail("batch output directory must exist and contain the session report");
  }
  if (std::filesystem::exists(config.sessionReportPath)) {
    fail("session report path must be new");
  }
  if (!validIdentity(config.modelId) ||
      !validIdentity(config.configurationId) ||
      !validIdentity(config.geometryId) || !validIdentity(config.dataId)) {
    fail("batch scientific/data identities must be lowercase SHA-256");
  }
  if (config.maximumConsecutiveTimeouts < 0) {
    fail("maximum consecutive timeouts cannot be negative");
  }
  // A Collector session is bound to one immutable Geometry ID. Replaying the
  // same frozen events is meaningful only when the Controller starts a new
  // one-Batch session after rebuilding EICrecon with the next Geometry. A
  // long-lived producer at one Geometry must instead contribute disjoint
  // accepted tracks to successive Batches.
  if (config.dataReusePolicy ==
          DataReusePolicy::replayFrozenEventsAcrossGeometry &&
      config.expectedBatches != 1) {
    fail("replay_frozen_events_across_geometry requires exactly one Batch "
         "per Collector session");
  }

  if (config.preserveIncompleteAtEos &&
      (config.expectedBatches != 0 ||
       config.dataReusePolicy != DataReusePolicy::disjointAcceptedTracks)) {
    fail("Incomplete batch preservation requires a continuous disjoint session");
  }

  struct ActiveBatch {
    std::size_t sequence{};
    std::uint64_t firstSequence{};
    bool precisionSet{};
    bool doublePrecision{};
    std::uintmax_t expectedBytes{};
    std::size_t scalarMeasurements{};
    std::size_t payloadBytes{};
    std::unique_ptr<Mille::MilleRecord> writer;
    std::filesystem::path outputPath;
    std::filesystem::path partialOutputPath;
    std::filesystem::path reportPath;
    std::filesystem::path completionPath;
    std::set<std::pair<std::uint64_t, std::uint64_t>> eventIdentities;
    nlohmann::json events = nlohmann::json::array();
  } batch;

  BatchCollectorResult result;
  std::size_t totalPayloadBytes = 0;
  std::set<std::pair<std::uint64_t, std::uint64_t>> allEventIdentities;
  nlohmann::json publishedBatches = nlohmann::json::array();
  bool sessionPrecisionSet = false;
  bool sessionDoublePrecision = false;
  int consecutiveTimeouts = 0;

  auto beginBatch = [&](const DecodedTrackRecord &decoded,
                        std::uint64_t sequence) {
    batch = ActiveBatch{};
    batch.sequence = result.batches;
    batch.firstSequence = sequence;
    batch.doublePrecision = decoded.buffer.doublePrecision;
    batch.precisionSet = true;
    const auto stem = batchStem(batch.sequence);
    batch.outputPath = config.outputDirectory / (stem + ".mille.dat");
    batch.reportPath = config.outputDirectory / (stem + ".report.json");
    batch.completionPath =
        config.outputDirectory / (stem + ".complete.json");
    if (std::filesystem::exists(batch.outputPath) ||
        std::filesystem::exists(batch.reportPath) ||
        std::filesystem::exists(batch.completionPath)) {
      fail("batch publication path already exists: " + stem);
    }
    batch.partialOutputPath = partialPath(batch.outputPath);
    reserveNew(batch.partialOutputPath);
    batch.writer = Mille::spawnMilleRecord(batch.partialOutputPath,
                                           batch.doublePrecision, false);
    if (!batch.writer) {
      fail("cannot create official temporary batch Mille writer");
    }
  };

  auto closeBatch = [&] {
    batch.writer->flushOutputFile();
    batch.writer.reset();
    if (std::filesystem::file_size(batch.partialOutputPath) !=
        batch.expectedBytes) {
      fail("batch output size differs from canonical record sizes");
    }
    fsyncFile(batch.partialOutputPath);
    if (verifyOfficialFile(batch.partialOutputPath, batch.doublePrecision) !=
        batch.events.size()) {
      fail("official reader record count differs for batch");
    }

  };

  auto finishBatch = [&](std::uint64_t streamId,
                         std::uint64_t lastSequence) {
    if (!batch.writer ||
        batch.events.size() != config.acceptedTracksPerBatch) {
      fail("attempted to publish an incomplete Alignment Batch");
    }
    closeBatch();

    publishExclusive(batch.partialOutputPath, batch.outputPath);
    const nlohmann::json report = {
        {"schema", "telescope-mille-batch-report-v1"},
        {"passed", true},
        {"protocol_version", 3},
        {"stream_id", streamId},
        {"batch_sequence", batch.sequence},
        {"first_sequence", batch.firstSequence},
        {"last_sequence", lastSequence},
        {"accepted_tracks_per_batch", config.acceptedTracksPerBatch},
        {"accepted_tracks", batch.events.size()},
        {"scalar_measurements", batch.scalarMeasurements},
        {"payload_bytes", batch.payloadBytes},
        {"output_bytes", batch.expectedBytes},
        {"double_precision", batch.doublePrecision},
        {"model_id", config.modelId},
        {"configuration_id", config.configurationId},
        {"geometry_id", config.geometryId},
        {"data_id", config.dataId},
        {"data_reuse_policy", dataReusePolicyName(config.dataReusePolicy)},
        {"final_path", batch.outputPath.string()},
        {"published", true},
        {"events", batch.events}};
    publishJson(batch.reportPath, report);
    publishJson(batch.completionPath,
                {{"schema", "telescope-mille-batch-complete-v1"},
                 {"passed", true},
                 {"stream_id", streamId},
                 {"batch_sequence", batch.sequence},
                 {"geometry_id", config.geometryId},
                 {"data_id", config.dataId},
                 {"report", batch.reportPath.string()},
                 {"mille", batch.outputPath.string()}});

    result.batchResults.push_back(
        {batch.sequence,
         batch.firstSequence,
         lastSequence,
         batch.events.size(),
         batch.scalarMeasurements,
         batch.expectedBytes,
         batch.outputPath,
         batch.reportPath,
         batch.completionPath});
    publishedBatches.push_back(
        {{"batch_sequence", batch.sequence},
         {"first_sequence", batch.firstSequence},
         {"last_sequence", lastSequence},
         {"geometry_id", config.geometryId},
         {"data_id", config.dataId},
         {"report", batch.reportPath.string()},
         {"complete", batch.completionPath.string()},
         {"mille", batch.outputPath.string()}});
    ++result.batches;
    batch = ActiveBatch{};
  };

  for (;;) {
    transport::ReceivedStreamMessage message;
    try {
      message = receiver.receiveNext();
      consecutiveTimeouts = 0;
    } catch (const transport::TransportTimeout &) {
      if (config.maximumConsecutiveTimeouts != 0 &&
          ++consecutiveTimeouts >= config.maximumConsecutiveTimeouts) {
        fail("Batch DATA/EOS idle deadline expired");
      }
      continue;
    }

    if (message.kind == transport::StreamMessageKind::endOfStream) {
      if (result.records == 0 || message.streamId != result.streamId ||
          message.sequence != result.records) {
        fail("Batch session EOS stream/sequence is invalid");
      }
      if (config.expectedBatches != 0 &&
          result.batches != config.expectedBatches) {
        fail("EOS arrived before the configured number of Batches");
      }
      nlohmann::json incomplete;
      if (batch.writer) {
        if (!config.preserveIncompleteAtEos) {
          fail("EOS arrived with an incomplete Alignment Batch");
        }
        closeBatch();
        const auto stem = batchStem(batch.sequence) + ".incomplete";
        const auto binary = config.outputDirectory / (stem + ".mille.dat");
        const auto report = config.outputDirectory / (stem + ".json");
        publishExclusive(batch.partialOutputPath, binary);
        incomplete = {{"schema", "telescope-mille-incomplete-batch-v1"},
                      {"pede_eligible", false}, {"stream_id", result.streamId},
                      {"batch_sequence", batch.sequence}, {"geometry_id", config.geometryId},
                      {"accepted_tracks", batch.events.size()},
                      {"accepted_tracks_per_batch", config.acceptedTracksPerBatch},
                      {"mille", binary.string()}, {"events", batch.events}};
        publishJson(report, incomplete);
        incomplete = report.string();
      }
      nlohmann::json session = {
          {"schema", "telescope-mille-batch-session-v1"},
          {"passed", true},
          {"protocol_version", 3},
          {"stream_id", result.streamId},
          {"accepted_tracks_per_batch", config.acceptedTracksPerBatch},
          {"expected_batches", config.expectedBatches},
          {"batches", result.batches},
          {"records", result.records},
          {"scalar_measurements", result.scalarMeasurements},
          {"payload_bytes", totalPayloadBytes},
          {"double_precision", sessionDoublePrecision},
          {"eos_sequence", message.sequence},
          {"model_id", config.modelId},
          {"configuration_id", config.configurationId},
          {"geometry_id", config.geometryId},
          {"data_id", config.dataId},
          {"data_reuse_policy", dataReusePolicyName(config.dataReusePolicy)},
          {"batch_reports", publishedBatches}};
      if (!incomplete.is_null()) {
        session["incomplete_batch_report"] = incomplete;
      }
      publishJson(config.sessionReportPath, session);
      receiver.acknowledgeLast();
      return result;
    }

    if (message.encoding != transport::PayloadEncoding::milleRecordFlatBuffer) {
      fail("Batch DATA payload is not an EMIL Mille record");
    }
    if (config.expectedBatches != 0 &&
        result.batches >= config.expectedBatches && !batch.writer) {
      fail("received DATA beyond the configured number of Batches");
    }
    auto decoded = deserializeTrackRecord(message.payload);
    const auto &metadata = decoded.metadata;
    if (metadata.streamId != message.streamId ||
        metadata.sequence != message.sequence ||
        metadata.sequence != result.records) {
      fail("Batch transport and FlatBuffers stream sequence differ");
    }
    if (result.records == 0) {
      result.streamId = message.streamId;
    }
    if (message.streamId != result.streamId ||
        metadata.modelId != config.modelId ||
        metadata.configurationId != config.configurationId ||
        metadata.geometryId != config.geometryId) {
      fail("Batch stream or scientific identity changed");
    }
    if (!sessionPrecisionSet) {
      sessionDoublePrecision = decoded.buffer.doublePrecision;
      sessionPrecisionSet = true;
    } else if (decoded.buffer.doublePrecision != sessionDoublePrecision) {
      fail("Mille precision changed inside the Collector session");
    }
    if (!batch.writer) {
      beginBatch(decoded, message.sequence);
    }
    if (!batch.precisionSet ||
        decoded.buffer.doublePrecision != batch.doublePrecision) {
      fail("Mille precision changed inside an Alignment Batch");
    }

    const auto identity =
        std::make_pair(metadata.runNumber, metadata.eventNumber);
    if (!batch.eventIdentities.insert(identity).second) {
      fail("duplicate run/event identity inside an Alignment Batch");
    }
    if (config.dataReusePolicy == DataReusePolicy::disjointAcceptedTracks &&
        !allEventIdentities.insert(identity).second) {
      fail("run/event identity was reused across disjoint Batches");
    }

    BufferReader source(decoded.buffer);
    if (!batch.writer->copyRecord(source)) {
      fail("official Mille copyRecord rejected a Batch record");
    }
    batch.writer->writeRecord();
    batch.writer->flushOutputFile();
    const auto entries = decoded.buffer.intBuffer.size();
    batch.expectedBytes += sizeof(std::int32_t) +
                           entries * (batch.doublePrecision ? sizeof(double)
                                                            : sizeof(float)) +
                           entries * sizeof(std::int32_t);
    if (std::filesystem::file_size(batch.partialOutputPath) !=
        batch.expectedBytes) {
      fail("temporary Batch output did not reach canonical flushed size");
    }
    fsyncFile(batch.partialOutputPath);

    ++result.records;
    result.scalarMeasurements += metadata.scalarMeasurements;
    totalPayloadBytes += message.payload.size();
    batch.scalarMeasurements += metadata.scalarMeasurements;
    batch.payloadBytes += message.payload.size();
    batch.events.push_back({{"sequence", metadata.sequence},
                            {"run_number", metadata.runNumber},
                            {"event_number", metadata.eventNumber},
                            {"scalar_measurements",
                             metadata.scalarMeasurements}});

    if (batch.events.size() == config.acceptedTracksPerBatch) {
      finishBatch(message.streamId, message.sequence);
    }
    // For the final track this ACK follows complete durable Batch publication;
    // for an intermediate track it follows the same per-record fsync guarantee.
    receiver.acknowledgeLast();
  }
}

} // namespace eic::telescope::streaming::mille
