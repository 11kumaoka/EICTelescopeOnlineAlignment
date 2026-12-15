#pragma once

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

namespace eic::telescope::streaming::transport {
class TimeframeReceiver;
}

namespace eic::telescope::streaming::mille {

std::size_t inspectMilleFile(const std::filesystem::path& path, bool doublePrecision);

struct CollectorConfig {
  std::filesystem::path outputPath;
  std::filesystem::path reportPath;
  std::size_t expectedRecords{};
  std::string modelId;
  std::string configurationId;
  std::string geometryId;
  // Zero disables the Collector-side idle deadline. The supervising process is
  // then responsible for deciding when an idle receiver should be stopped.
  int maximumConsecutiveTimeouts{10};
};

struct CollectorResult {
  std::uint64_t streamId{};
  std::size_t records{};
  std::size_t scalarMeasurements{};
  std::uintmax_t outputBytes{};
};

enum class DataReusePolicy {
  // Consecutive Batches from one immutable-Geometry producer contain distinct
  // accepted run/event identities.
  disjointAcceptedTracks,
  // The Controller replays one frozen event set after restarting EICrecon for
  // a new Geometry. This policy requires exactly one Batch per session.
  replayFrozenEventsAcrossGeometry,
};

const char *dataReusePolicyName(DataReusePolicy policy);
DataReusePolicy parseDataReusePolicy(const std::string &name);

struct BatchCollectorConfig {
  std::filesystem::path outputDirectory;
  std::filesystem::path sessionReportPath;
  std::size_t acceptedTracksPerBatch{};
  // Zero keeps accepting complete batches until producer EOS. A nonzero value
  // rejects both early EOS and DATA beyond the configured batch count.
  std::size_t expectedBatches{};
  std::string modelId;
  std::string configurationId;
  std::string geometryId;
  std::string dataId;
  DataReusePolicy dataReusePolicy{DataReusePolicy::disjointAcceptedTracks};
  // Zero disables the Collector-side idle deadline. This is intended for a
  // receiver-first run whose external producer may connect much later.
  int maximumConsecutiveTimeouts{10};
  bool preserveIncompleteAtEos{false};
};

struct BatchResult {
  std::size_t batchSequence{};
  std::uint64_t firstSequence{};
  std::uint64_t lastSequence{};
  std::size_t acceptedTracks{};
  std::size_t scalarMeasurements{};
  std::uintmax_t outputBytes{};
  std::filesystem::path outputPath;
  std::filesystem::path reportPath;
  std::filesystem::path completionPath;
};

struct BatchCollectorResult {
  std::uint64_t streamId{};
  std::size_t batches{};
  std::size_t records{};
  std::size_t scalarMeasurements{};
  std::vector<BatchResult> batchResults;
};

// Receives exactly one stream. DATA is acknowledged only after the canonical
// official Mille record is flushed and fsync'd. EOS is acknowledged only after
// exact-count validation and exclusive publication of output and report.
CollectorResult collectMilleRecords(transport::TimeframeReceiver &receiver,
                                    const CollectorConfig &config);

// Receives one long-lived stream and durably publishes a complete Alignment
// Batch after every acceptedTracksPerBatch DATA records. The DATA completing a
// batch is acknowledged only after its official Mille binary, report, and
// completion marker have all been published. By default EOS requires a boundary.
BatchCollectorResult
collectMilleBatches(transport::TimeframeReceiver &receiver,
                    const BatchCollectorConfig &config);

} // namespace eic::telescope::streaming::mille
