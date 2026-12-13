#include "streaming/TelescopeZmqEventSource.h"
#include "alignment/AlignmentContextFactory.h"

#include "TelescopeTimeframeSerialization.h"
#include "TelescopeZmqTransport.h"

#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <JANA/JEventProcessor.h>
#include <JANA/JFactoryGenerator.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <nlohmann/json.hpp>
#include <podio/Frame.h>

#include <array>
#include <atomic>
#include <bit>
#include <chrono>
#include <cstdint>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

#include <unistd.h>

namespace {

constexpr std::size_t kEventCount = 64;
constexpr std::uint64_t kFirstEventNumber = 91;
constexpr std::uint64_t kAlignmentBoundary = 32;
constexpr std::string_view kRunId = "event-source-receipt-test";
constexpr std::string_view kAdvertisedEndpoint =
    "tcp://telescope-receiver:5555";

podio::Frame fixture(std::size_t index) {
  podio::Frame frame;
  edm4hep::EventHeaderCollection headers;
  auto header = headers.create();
  header.setEventNumber(kFirstEventNumber + index);
  header.setRunNumber(17 + index);
  header.setTimeStamp(1234567890 + index);
  header.setWeight(-0.0);
  header.addToWeights(0.75 + static_cast<double>(index));
  frame.put(std::move(headers), "EventHeader");

  edm4eic::RawTrackerHitCollection hits;
  auto first = hits.create();
  first.setCellID(0x123456789abcdef0ULL + index);
  first.setCharge(-37 - static_cast<std::int32_t>(index));
  first.setTimeStamp(81 + static_cast<std::int32_t>(index));
  auto second = hits.create();
  second.setCellID(42 + index);
  second.setCharge(105 + static_cast<std::int32_t>(index));
  second.setTimeStamp(-901 - static_cast<std::int32_t>(index));
  frame.put(std::move(hits), "TelescopeChannels");

  edm4eic::RawTrackerHitCollection timingHits;
  auto timing = timingHits.create();
  timing.setCellID(0xffffffffffffffffULL - index);
  timing.setCharge(-11 - static_cast<std::int32_t>(index));
  timing.setTimeStamp(29 + static_cast<std::int32_t>(index));
  frame.put(std::move(timingHits), "TimingRawHits");
  return frame;
}

class CollectionAudit final : public JEventProcessor {
public:
  std::atomic<int> processed{};
  std::array<std::atomic_bool, kEventCount> seen{};

  void Process(const std::shared_ptr<const JEvent> &event) override {
    // Keep one worker deliberately slower than the receiver so the test
    // crosses both the ZeroMQ and application FIFO high-water marks.
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
    const auto eventNumber = event->GetEventNumber();
    if (eventNumber < kFirstEventNumber ||
        eventNumber >= kFirstEventNumber + kEventCount) {
      throw std::runtime_error("JEventのevent番号が範囲外です");
    }
    const auto index =
        static_cast<std::size_t>(eventNumber - kFirstEventNumber);
    const auto* context = event->GetSingle<telescope::EventAlignmentContext>("TelescopeAlignment");
    const auto version = index < kAlignmentBoundary ? 0U : 1U;
    if (!context || context->sequence != index || context->version != version) {
      throw std::runtime_error("Alignment context differs from the input assignment");
    }
    const auto& snapshot =
        context->geometry.get<telescope::GeometryAlignmentService::SnapshotPtr>();
    if (snapshot->version != version || snapshot->correction.size() != version ||
        (version == 1 && snapshot->correction.at(42).translation().y() != 0.15)) {
      throw std::runtime_error("Alignment context does not own the assigned sensor transforms");
    }
    if (event->GetRunNumber() != 17 + index) {
      throw std::runtime_error("JEventのevent/run番号が一致しません");
    }
    const auto *headers =
        event->GetCollection<edm4hep::EventHeader>("EventHeader");
    const auto *hits =
        event->GetCollection<edm4eic::RawTrackerHit>("TelescopeChannels");
    const auto *timingHits =
        event->GetCollection<edm4eic::RawTrackerHit>("TimingRawHits");
    if (headers == nullptr || headers->size() != 1 || hits == nullptr ||
        hits->size() != 2 || timingHits == nullptr || timingHits->size() != 1) {
      throw std::runtime_error("JEventのPODIO collectionが一致しません");
    }
    const auto header = (*headers)[0];
    if (header.getEventNumber() != kFirstEventNumber + index ||
        header.getRunNumber() != 17 + index ||
        header.getTimeStamp() != 1234567890 + index ||
        std::bit_cast<std::uint64_t>(header.getWeight()) !=
            std::bit_cast<std::uint64_t>(-0.0) ||
        header.weights_size() != 1 ||
        std::bit_cast<std::uint64_t>(header.getWeights(0)) !=
            std::bit_cast<std::uint64_t>(0.75 + static_cast<double>(index))) {
      throw std::runtime_error("EventHeader metadataが変化しました");
    }
    if ((*hits)[0].getCellID() != 0x123456789abcdef0ULL + index ||
        (*hits)[0].getCharge() != -37 - static_cast<std::int32_t>(index) ||
        (*hits)[0].getTimeStamp() != 81 + static_cast<std::int32_t>(index) ||
        (*hits)[1].getCellID() != 42 + index ||
        (*hits)[1].getCharge() != 105 + static_cast<std::int32_t>(index) ||
        (*hits)[1].getTimeStamp() != -901 - static_cast<std::int32_t>(index)) {
      throw std::runtime_error(
          "JEventのRawTrackerHit値または順序が変化しました");
    }
    if ((*timingHits)[0].getCellID() != 0xffffffffffffffffULL - index ||
        (*timingHits)[0].getCharge() !=
            -11 - static_cast<std::int32_t>(index) ||
        (*timingHits)[0].getTimeStamp() !=
            29 + static_cast<std::int32_t>(index)) {
      throw std::runtime_error("追加RawTrackerHit collectionが変化しました");
    }
    const auto *frame = event->GetSingle<podio::Frame>();
    const std::vector<std::string> expectedNames{
        "EventHeader", "TelescopeChannels", "TimingRawHits"};
    if (frame == nullptr || frame->getAvailableCollections() != expectedNames) {
      throw std::runtime_error("JEventがPODIO Frameを所有していません");
    }
    if (seen[index].exchange(true)) {
      throw std::runtime_error("同じeventを重複処理しました");
    }
    ++processed;
  }
};

class TemporaryDirectory {
public:
  TemporaryDirectory() {
    const auto ticks =
        std::chrono::steady_clock::now().time_since_epoch().count();
    path = std::filesystem::temp_directory_path() /
           ("tzjes-" + std::to_string(::getpid()) + "-" +
            std::to_string(ticks));
    if (!std::filesystem::create_directory(path)) {
      throw std::runtime_error("一意なEventSource test directoryを作れません");
    }
  }
  ~TemporaryDirectory() {
    std::error_code error;
    std::filesystem::remove_all(path, error);
  }

  TemporaryDirectory(const TemporaryDirectory &) = delete;
  TemporaryDirectory &operator=(const TemporaryDirectory &) = delete;

  std::filesystem::path path;
};

nlohmann::json readJson(const std::filesystem::path &path) {
  std::ifstream input(path);
  if (!input) {
    throw std::runtime_error("receiptを開けません: " + path.string());
  }
  return nlohmann::json::parse(input);
}

} // namespace

int main(int argc, char **argv) {
  try {
    if (argc > 2) {
      throw std::runtime_error(
          "使用法: TelescopeZmqEventSourceTest [NTHREADS]");
    }
    const int threadCount = argc == 2 ? std::stoi(argv[1]) : 1;
    if (threadCount != 1 && threadCount != 4) {
      throw std::runtime_error("NTHREADSは1または4を指定してください");
    }
    std::vector<eic::telescope::streaming::SerializedTimeframe> serialized;
    serialized.reserve(kEventCount);
    for (std::size_t i = 0; i < kEventCount; ++i) {
      auto sourceFrame = fixture(i);
      serialized.push_back(eic::telescope::streaming::serializeTimeframe(
          sourceFrame, "events", i));
    }
    TemporaryDirectory temporary;
    const auto endpoint =
        "ipc://" + (temporary.path / "stream.ipc").string();
    const auto readyPath = temporary.path / "source-ready.json";
    const auto eosPath = temporary.path / "source-eos.json";
    const auto progressPath = temporary.path / "source-progress.json";
    const auto resource = "telescope-zmq-ack:" + endpoint;
    const auto legacyResource = "telescope-zmq:" + endpoint;

    JEventSourceGeneratorT<TelescopeZmqEventSource> generator;
    if (generator.CheckOpenable(resource) != 1.0 ||
        generator.CheckOpenable(legacyResource) != 1.0 ||
        generator.CheckOpenable("not-a-zmq-source") != 0.0) {
      throw std::runtime_error("JEventSourceGeneratorのresource判定が不正です");
    }

    auto alignment = std::make_unique<telescope::GeometryAlignmentService>(
        telescope::SensorTransforms{});
    Acts::Transform3 shifted = Acts::Transform3::Identity();
    shifted.translation().y() = 0.15;
    if (!alignment->schedule(0, 1, kAlignmentBoundary, {{42, shifted}})) {
      throw std::runtime_error("Could not schedule source alignment test transition");
    }

    JApplication application;
    application.SetParameterValue("jana:loglevel", "off");
    application.SetParameterValue("nthreads", threadCount);
    application.Add(new JFactoryGeneratorT<telescope::AlignmentContextFactory>());
    application.SetParameterValue("telescope_zmq_source:ready_file",
                                  readyPath.string());
    application.SetParameterValue("telescope_zmq_source:eos_file",
                                  eosPath.string());
    application.SetParameterValue("telescope_zmq_source:progress_file",
                                  progressPath.string());
    application.SetParameterValue(
        "telescope_zmq_source:progress_interval_events", 1);
    application.SetParameterValue("telescope_zmq_source:run_id",
                                  std::string(kRunId));
    application.SetParameterValue("telescope_zmq_source:advertised_endpoint",
                                  std::string(kAdvertisedEndpoint));
    auto *source = new TelescopeZmqEventSource(resource, &application, std::move(alignment));
    auto *audit = new CollectionAudit();
    application.Add(source);
    application.Add(audit);

    std::exception_ptr senderError;
    std::thread sender([&] {
      try {
        const auto readyDeadline =
            std::chrono::steady_clock::now() + std::chrono::seconds(10);
        while (!std::filesystem::exists(readyPath) &&
               std::chrono::steady_clock::now() < readyDeadline) {
          std::this_thread::sleep_for(std::chrono::milliseconds(10));
        }
        const bool readyPublished = std::filesystem::exists(readyPath);
        const auto initialProgress = readJson(progressPath);
        if (initialProgress.value("schema", std::string{}) !=
                "telescope-zmq-source-progress-v1" ||
            initialProgress.value("pid", 0) != ::getpid() ||
            initialProgress.value("run_id", std::string{}) != kRunId ||
            initialProgress.value("protocol", std::string{}) != "ack-v3" ||
            initialProgress.value("data_messages_emitted", 1ULL) != 0ULL ||
            !initialProgress.at("last_stream_id").is_null() ||
            !initialProgress.at("last_data_sequence").is_null() ||
            !initialProgress.at("last_event_number").is_null() ||
            !initialProgress.at("last_run_number").is_null()) {
          throw std::runtime_error("initial progress receiptが一致しません");
        }
        eic::telescope::streaming::transport::TransportOptions options;
        options.timeout = std::chrono::milliseconds(10000);
        options.deliveryMode = eic::telescope::streaming::transport::
            DeliveryMode::acknowledgedRequestReply;
        eic::telescope::streaming::transport::TimeframeSender transport(
            endpoint, options);
        transport.beginStream(0xabc123ULL);
        for (std::size_t i = 0; i < serialized.size(); ++i) {
          transport.sendTimeframe(serialized[i].bytes);
          if (i == 0) {
            const auto progressDeadline =
                std::chrono::steady_clock::now() + std::chrono::seconds(5);
            while (readJson(progressPath).value("data_messages_emitted", 0ULL) <
                       1ULL &&
                   std::chrono::steady_clock::now() < progressDeadline) {
              std::this_thread::sleep_for(std::chrono::milliseconds(10));
            }
            const auto progress = readJson(progressPath);
            if (progress.value("data_messages_emitted", 0ULL) != 1ULL ||
                progress.value("last_stream_id", 0ULL) != 0xabc123ULL ||
                progress.value("last_data_sequence", 99ULL) != 0ULL ||
                progress.value("last_event_number", 0ULL) !=
                    kFirstEventNumber ||
                progress.value("last_run_number", 0ULL) != 17ULL) {
              throw std::runtime_error("live progress receiptが一致しません");
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(700));
          }
        }
        transport.endStream();
        if (!readyPublished) {
          throw std::runtime_error(
              "receiver bind後のready receiptが公開されませんでした");
        }
        const auto ready = readJson(readyPath);
        if (ready.value("schema", std::string{}) !=
                "telescope-zmq-source-ready-v1" ||
            ready.value("pid", 0) != ::getpid() ||
            ready.value("run_id", std::string{}) != kRunId ||
            ready.value("protocol", std::string{}) != "ack-v3" ||
            ready.value("payload_encoding", std::string{}) !=
                "telescope-flatbuffers" ||
            ready.value("timeframe_wire_schema_version", 0U) !=
                eic::telescope::streaming::kWireSchemaVersion ||
            ready.value("event_header_podio_schema_version", 0U) !=
                edm4hep::EventHeaderCollection{}.getSchemaVersion() ||
            ready.value("raw_tracker_hit_podio_schema_version", 0U) !=
                edm4eic::RawTrackerHitCollection{}.getSchemaVersion() ||
            ready.value("bound_endpoint", std::string{}) != endpoint ||
            ready.value("advertised_endpoint", std::string{}) !=
                kAdvertisedEndpoint ||
            ready.value("poll_timeout_ms", 0) != 250 ||
            ready.value("max_payload_bytes", 0ULL) !=
                64ULL * 1024ULL * 1024ULL ||
            ready.value("high_water_mark", 0) != 10) {
          throw std::runtime_error("ready receiptの内容が一致しません");
        }
      } catch (...) {
        senderError = std::current_exception();
      }
    });

    std::exception_ptr applicationError;
    try {
      application.Run();
    } catch (...) {
      applicationError = std::current_exception();
    }
    sender.join();
    if (senderError) {
      std::rethrow_exception(senderError);
    }
    if (applicationError) {
      std::rethrow_exception(applicationError);
    }
    if (audit->processed.load() != kEventCount ||
        source->GetEmittedEventCount() != kEventCount) {
      throw std::runtime_error("JANAが正確に64 eventを処理しませんでした");
    }
    for (const auto &seen : audit->seen) {
      if (!seen.load()) {
        throw std::runtime_error("ZeroMQ streamのeventが欠落しました");
      }
    }
    if (!std::filesystem::exists(eosPath)) {
      throw std::runtime_error("EOS receiptが公開されませんでした");
    }
    const auto eos = readJson(eosPath);
    if (eos.value("schema", std::string{}) !=
            "telescope-zmq-source-eos-v1" ||
        eos.value("pid", 0) != ::getpid() ||
        eos.value("run_id", std::string{}) != kRunId ||
        eos.value("protocol", std::string{}) != "ack-v3" ||
        eos.value("payload_encoding", std::string{}) !=
            "telescope-flatbuffers" ||
        eos.value("timeframe_wire_schema_version", 0U) !=
            eic::telescope::streaming::kWireSchemaVersion ||
        eos.value("event_header_podio_schema_version", 0U) !=
            edm4hep::EventHeaderCollection{}.getSchemaVersion() ||
        eos.value("raw_tracker_hit_podio_schema_version", 0U) !=
            edm4eic::RawTrackerHitCollection{}.getSchemaVersion() ||
        eos.value("bound_endpoint", std::string{}) != endpoint ||
        eos.value("advertised_endpoint", std::string{}) !=
            kAdvertisedEndpoint ||
        eos.value("stream_id", 0ULL) != 0xabc123ULL ||
        eos.value("eos_sequence", 0ULL) != kEventCount ||
        eos.value("data_messages_emitted", 0ULL) != kEventCount) {
      throw std::runtime_error("EOS receiptの内容が一致しません");
    }
    const auto progress = readJson(progressPath);
    if (progress.value("schema", std::string{}) !=
            "telescope-zmq-source-progress-v1" ||
        progress.value("pid", 0) != ::getpid() ||
        progress.value("run_id", std::string{}) != kRunId ||
        progress.value("protocol", std::string{}) != "ack-v3" ||
        progress.value("data_messages_emitted", 0ULL) != kEventCount ||
        progress.value("last_stream_id", 0ULL) != 0xabc123ULL ||
        progress.value("last_data_sequence", 0ULL) != kEventCount - 1 ||
        progress.value("last_event_number", 0ULL) !=
            kFirstEventNumber + kEventCount - 1 ||
        progress.value("last_run_number", 0ULL) != 17 + kEventCount - 1) {
      throw std::runtime_error("final progress receiptの内容が一致しません");
    }

    std::cout << "ZeroMQ複数event JEventSource統合テストに成功しました: "
              << "nthreads=" << threadCount << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << "ZeroMQ JEventSource統合テストに失敗しました: " << error.what()
              << '\n';
    return 1;
  }
}
