#include "MilleCollector.h"
#include "MilleRecordOutput.h"
#include "MilleTrackRecordSerialization.h"
#include "MilleZmqRecordOutput.h"
#include "TelescopeZmqTransport.h"

#include <Mille/MilleFactory.h>
#include <Mille/MilleRecord.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <future>
#include <iterator>
#include <stdexcept>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

namespace {

class CapturingRecord final : public Mille::MilleRecord {
public:
  CapturingRecord() : Mille::MilleRecord(true, false) {}
  void writeRecord() override {}
  void flushOutputFile() override {}
  void resetOutputFile() override {}
};

void fillRecord(Mille::MilleRecord &record, double offset) {
  const std::vector<unsigned int> localLabels{1, 2, 3, 4};
  const std::vector<int> globalLabels{700102, 700104};
  record.addData(0.125 + offset, 1., localLabels,
                 std::vector<double>{1., 0., 2., 0.}, globalLabels,
                 std::vector<double>{0.25, -0.5});
  record.addData(-0.375 - offset, 1., localLabels,
                 std::vector<double>{0., 1., 0., 2.}, globalLabels,
                 std::vector<double>{-0.75, 0.125});
}

std::vector<char> bytes(const std::filesystem::path &path) {
  std::ifstream input(path, std::ios::binary);
  if (!input) {
    throw std::runtime_error("test output cannot be opened");
  }
  return {std::istreambuf_iterator<char>(input),
          std::istreambuf_iterator<char>()};
}

} // namespace

int main(int argc, char**) {
  const bool continuous = argc > 1;
  const std::uint64_t batchSize = continuous ? 1000 : 2;
  const auto directory = std::filesystem::temp_directory_path() /
      ("telescope-mille-streaming-test-" + std::to_string(::getpid()));
  if (!std::filesystem::create_directory(directory)) {
    throw std::runtime_error("test directory already exists");
  }
  const auto directPath = directory / "direct.dat";
  const auto collectedPath = directory / "collected.dat";
  const auto reportPath = directory / "collector.json";

  constexpr std::uint64_t streamId = 0x123456789abcdef0ULL;
  const std::string model(64, 'a');
  const std::string configuration(64, 'b');
  const std::string geometry(64, 'c');
  std::vector<eic::telescope::streaming::mille::SerializedTrackRecord>
      payloads;
  {
    auto direct = Mille::spawnMilleRecord(directPath.string(), true, false);
    if (!direct) {
      throw std::runtime_error("official direct writer unavailable");
    }
    for (std::uint64_t sequence = 0; sequence < 2; ++sequence) {
      CapturingRecord capture;
      fillRecord(capture, static_cast<double>(sequence));
      fillRecord(*direct, static_cast<double>(sequence));
      direct->writeRecord();
      const eic::telescope::streaming::mille::TrackRecordMetadata metadata{
          streamId, sequence, 17, 100 + sequence, model, configuration,
          geometry, 2};
      auto serialized =
          eic::telescope::streaming::mille::serializeTrackRecord(
              capture.getBuffer(), metadata);
      const auto decoded =
          eic::telescope::streaming::mille::deserializeTrackRecord(
              serialized.bytes);
      if (decoded.metadata.sequence != sequence ||
          decoded.buffer.intBuffer != capture.getBuffer().intBuffer ||
          decoded.buffer.doubleBuffer != capture.getBuffer().doubleBuffer) {
        throw std::runtime_error("EMIL exact round trip failed");
      }
      payloads.push_back(std::move(serialized));
    }
    direct->flushOutputFile();
  }

  auto receiverOptions =
      eic::telescope::streaming::transport::TransportOptions{};
  receiverOptions.timeout = std::chrono::milliseconds(2000);
  receiverOptions.deliveryMode = eic::telescope::streaming::transport::
      DeliveryMode::acknowledgedRequestReply;
  receiverOptions.deferAcknowledgement = true;
  std::promise<std::string> endpointPromise;
  auto endpointFuture = endpointPromise.get_future();
  std::promise<void> collectedPromise;
  auto collectedFuture = collectedPromise.get_future();
  std::thread collector([&] {
    try {
      eic::telescope::streaming::transport::TimeframeReceiver receiver(
          "tcp://127.0.0.1:*", receiverOptions);
      endpointPromise.set_value(receiver.boundEndpoint());
      eic::telescope::streaming::mille::CollectorConfig config{
          collectedPath, reportPath, payloads.size(), model, configuration,
          geometry, 3};
      (void)eic::telescope::streaming::mille::collectMilleRecords(receiver,
                                                                  config);
      collectedPromise.set_value();
    } catch (...) {
      try {
        endpointPromise.set_exception(std::current_exception());
      } catch (...) {
      }
      collectedPromise.set_exception(std::current_exception());
    }
  });

  try {
    auto output = eicrecon::telescope::makeZmqMilleRecordOutput(
        {endpointFuture.get(), streamId, model, configuration, geometry, 2000,
         3});
    for (std::uint64_t sequence = 0; sequence < payloads.size(); ++sequence) {
      auto &record = output->beginRecord({17, 100 + sequence});
      fillRecord(record, static_cast<double>(sequence));
      output->commitRecord(2);
    }
    output->finish();
    collectedFuture.get();
  } catch (...) {
    collector.join();
    throw;
  }
  collector.join();

  if (!std::filesystem::is_regular_file(reportPath) ||
      bytes(directPath) != bytes(collectedPath)) {
    throw std::runtime_error(
        "official direct and collected Mille binaries are not byte-identical");
  }

  // One producer stream can durably publish independent Batches without
  // stopping EICrecon. The commit completing Batch 0 does not return until its
  // binary/report/completion marker exist, then the same sender continues.
  const auto batchDirectory = directory / "batches";
  if (!std::filesystem::create_directory(batchDirectory)) {
    throw std::runtime_error("batch test directory already exists");
  }
  const auto sessionReport = batchDirectory / "session.report.json";
  const std::string dataIdentity(64, 'd');
  constexpr std::uint64_t batchStreamId = streamId + 1;
  std::vector<std::filesystem::path> directBatchPaths;
  for (std::uint64_t batchSequence = 0; batchSequence < 2; ++batchSequence) {
    const auto path =
        directory / ("direct-batch-" + std::to_string(batchSequence) + ".dat");
    directBatchPaths.push_back(path);
    auto direct = Mille::spawnMilleRecord(path.string(), true, false);
    if (!direct) {
      throw std::runtime_error("official direct Batch writer unavailable");
    }
    for (std::uint64_t local = 0; local < batchSize; ++local) {
      fillRecord(*direct, 10. + static_cast<double>(batchSize * batchSequence + local));
      direct->writeRecord();
    }
    direct->flushOutputFile();
  }

  std::promise<std::string> batchEndpointPromise;
  auto batchEndpointFuture = batchEndpointPromise.get_future();
  std::promise<eic::telescope::streaming::mille::BatchCollectorResult>
      batchResultPromise;
  auto batchResultFuture = batchResultPromise.get_future();
  std::thread batchCollector([&] {
    try {
      auto batchReceiverOptions = receiverOptions;
      batchReceiverOptions.timeout = std::chrono::milliseconds(10);
      eic::telescope::streaming::transport::TimeframeReceiver receiver(
          "tcp://127.0.0.1:*", batchReceiverOptions);
      batchEndpointPromise.set_value(receiver.boundEndpoint());
      eic::telescope::streaming::mille::BatchCollectorConfig config{
          batchDirectory,
          sessionReport,
          batchSize,
          continuous ? 0U : 2U,
          model,
          configuration,
          geometry,
          dataIdentity,
          eic::telescope::streaming::mille::DataReusePolicy::
              disjointAcceptedTracks,
          0, continuous};
      batchResultPromise.set_value(
          eic::telescope::streaming::mille::collectMilleBatches(receiver,
                                                                config));
    } catch (...) {
      try {
        batchEndpointPromise.set_exception(std::current_exception());
      } catch (...) {
      }
      batchResultPromise.set_exception(std::current_exception());
    }
  });

  try {
    const auto batchEndpoint = batchEndpointFuture.get();
    // Receiver-first operation may leave the Collector idle for arbitrarily
    // many transport polls before EICrecon produces its first accepted track.
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    auto output = eicrecon::telescope::makeZmqMilleRecordOutput(
        {batchEndpoint, batchStreamId, model, configuration,
         geometry, 2000, 3});
    for (std::uint64_t sequence = 0; sequence < 2 * batchSize + (continuous ? 1 : 0); ++sequence) {
      auto &record = output->beginRecord({18, 200 + sequence});
      fillRecord(record, 10. + static_cast<double>(sequence));
      output->commitRecord(2);
      if (sequence + 1 == batchSize) {
        if (!std::filesystem::is_regular_file(
                batchDirectory / "batch-000000.mille.dat") ||
            !std::filesystem::is_regular_file(
                batchDirectory / "batch-000000.report.json") ||
            !std::filesystem::is_regular_file(
                batchDirectory / "batch-000000.complete.json") ||
            std::filesystem::exists(sessionReport)) {
          throw std::runtime_error(
              "Batch 0 was not durably published before producer continuation");
        }
      }
    }
    output->finish();
    const auto batchResult = batchResultFuture.get();
    if (batchResult.streamId != batchStreamId || batchResult.batches != 2 ||
        batchResult.records != 2 * batchSize + (continuous ? 1 : 0) || batchResult.batchResults.size() != 2) {
      throw std::runtime_error("Batch Collector result is incomplete");
    }
  } catch (...) {
    batchCollector.join();
    throw;
  }
  batchCollector.join();

  for (std::size_t batchSequence = 0; batchSequence < 2; ++batchSequence) {
    const auto collected = batchDirectory /
        ("batch-00000" + std::to_string(batchSequence) + ".mille.dat");
    if (bytes(directBatchPaths[batchSequence]) != bytes(collected)) {
      throw std::runtime_error(
          "direct and streamed Alignment Batch binaries differ");
    }
  }
  if (!std::filesystem::is_regular_file(sessionReport)) {
    throw std::runtime_error("Batch session report was not published at EOS");
  }

  if (continuous) {
    const auto partial = batchDirectory / "batch-000002.incomplete.mille.dat";
    const auto report = batchDirectory / "batch-000002.incomplete.json";
    if (!std::filesystem::is_regular_file(partial) ||
        !std::filesystem::is_regular_file(report) ||
        std::filesystem::exists(batchDirectory / "batch-000002.complete.json")) {
      throw std::runtime_error("Incomplete tail was not preserved separately");
    }
  }

  // Cross-Geometry replay is a Controller policy: each Geometry runs in a
  // fresh one-Batch EICrecon/Collector session. It must not silently permit
  // repeated events in several Batches from one immutable-Geometry process.
  {
    eic::telescope::streaming::transport::TimeframeReceiver receiver(
        "tcp://127.0.0.1:*", receiverOptions);
    const eic::telescope::streaming::mille::BatchCollectorConfig config{
        batchDirectory,
        batchDirectory / "invalid-replay-session.json",
        2,
        2,
        model,
        configuration,
        geometry,
        dataIdentity,
        eic::telescope::streaming::mille::DataReusePolicy::
            replayFrozenEventsAcrossGeometry,
        3};
    bool rejected = false;
    try {
      (void)eic::telescope::streaming::mille::collectMilleBatches(receiver,
                                                                  config);
    } catch (const std::runtime_error &error) {
      rejected = std::string(error.what()).find(
                     "requires exactly one Batch per Collector session") !=
                 std::string::npos;
    }
    if (!rejected) {
      throw std::runtime_error(
          "cross-Geometry replay accepted several same-Geometry Batches");
    }
  }
  std::filesystem::remove_all(directory);
  return 0;
}
