#include "../monitoring/RunStatistics.h"
#include "../alignment/MosaixApproval.h"
#include "../MosaixLayout.h"
#include "../alignment/AlignmentContextFactory.h"
#include "TelescopeZmqEventSource.h"

#include "MosaixTimeframeConversion.h"
#include "MosaixZmqTransport.h"
#include "MosaixQueueCommit.h"
#include "MosaixReplayJournal.h"
#include "TelescopeTimeframeSerialization.h"
#include "TelescopeZmqTransport.h"

#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <algorithms/tracking/ActsGeometryProvider.h>
#include <algorithms/interfaces/ActsSvc.h>
#include <cmath>
#include <array>
#include <set>
#include <fstream>
#include <JANA/JException.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <nlohmann/json.hpp>
#include <podio/CollectionBase.h>
#include <podio/Frame.h>

#include <sys/file.h>
#include <cerrno>
#ifdef MOSAIX_STOP_TEST_ONLY
#include "StopTestBarrier.h"
#endif
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdio>
#include <cstring>
#include <deque>
#include <exception>
#include <filesystem>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <type_traits>
#include <unordered_map>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <unistd.h>

namespace {

constexpr std::string_view kMxtfPrefix = "mosaix-mxtf-ack:";
constexpr std::string_view kParentPrefix = "mosaix-tf-ack:";
constexpr unsigned kMosaixSystem = 201; // Development MOSAIX compact's system ID.
constexpr std::string_view kResourcePrefix = "telescope-zmq:";
constexpr std::string_view kAcknowledgedResourcePrefix = "telescope-zmq-ack:";
constexpr char kReadySchema[] = "telescope-zmq-source-ready-v1";
constexpr char kEosSchema[] = "telescope-zmq-source-eos-v1";
constexpr char kProgressSchema[] = "telescope-zmq-source-progress-v1";
constexpr char kPayloadEncoding[] = "telescope-flatbuffers";

nlohmann::json withPayloadCompatibility(bool parent, bool mxtf, nlohmann::json receipt) {
  receipt["payload_encoding"] = mxtf ? "mxtf-flatbuffers" : kPayloadEncoding;
  if (mxtf) {
    // MXTF has a file identifier but no numeric wire version.
    receipt["flatbuffer_identifier"] = "MXTF";
  } else {
    receipt["timeframe_wire_schema_version"] =
      parent ? eic::telescope::streaming::kMosaixWireVersion
             : eic::telescope::streaming::kWireSchemaVersion;
  }
  receipt["event_header_podio_schema_version"] =
      edm4hep::EventHeaderCollection{}.getSchemaVersion();
  receipt["raw_tracker_hit_podio_schema_version"] =
      edm4eic::RawTrackerHitCollection{}.getSchemaVersion();
  return receipt;
}

[[noreturn]] void receiptError(const std::string &message) {
  throw std::runtime_error("ZeroMQ EventSource receipt: " + message);
}

std::filesystem::path receiptPath(const std::string &configured,
                                  std::string_view label) {
  if (configured.empty()) {
    return {};
  }
  const auto path = std::filesystem::absolute(configured).lexically_normal();
  const auto directory = path.parent_path();
  if (!std::filesystem::is_directory(directory)) {
    receiptError(std::string(label) + " parent directory does not exist: " +
                 directory.string());
  }
  if (std::filesystem::exists(path)) {
    receiptError(std::string(label) + " must be a new path: " + path.string());
  }
  return path;
}

void fsyncDirectory(const std::filesystem::path &directory) {
  const int descriptor = ::open(directory.c_str(), O_RDONLY | O_DIRECTORY);
  if (descriptor < 0) {
    receiptError("cannot open parent directory for fsync: " +
                 directory.string() + ": " + std::strerror(errno));
  }
  if (::fsync(descriptor) != 0) {
    const auto saved = errno;
    ::close(descriptor);
    receiptError("parent directory fsync failed: " +
                 std::string(std::strerror(saved)));
  }
  if (::close(descriptor) != 0) {
    receiptError("parent directory close failed: " +
                 std::string(std::strerror(errno)));
  }
}

std::filesystem::path writeTemporaryJson(const std::filesystem::path &path,
                                         const nlohmann::json &value) {
  const auto temporary = path.parent_path() /
                         (path.filename().string() + ".partial-" +
                          std::to_string(::getpid()));
  const int descriptor =
      ::open(temporary.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0644);
  if (descriptor < 0) {
    receiptError("cannot reserve temporary path: " + temporary.string() +
                 ": " + std::strerror(errno));
  }

  const auto payload = value.dump(2) + '\n';
  std::size_t offset = 0;
  while (offset < payload.size()) {
    const auto written =
        ::write(descriptor, payload.data() + offset, payload.size() - offset);
    if (written < 0 && errno == EINTR) {
      continue;
    }
    if (written <= 0) {
      const auto saved = errno;
      ::close(descriptor);
      ::unlink(temporary.c_str());
      receiptError("write failed: " + std::string(std::strerror(saved)));
    }
    offset += static_cast<std::size_t>(written);
  }
  if (::fsync(descriptor) != 0) {
    const auto saved = errno;
    ::close(descriptor);
    ::unlink(temporary.c_str());
    receiptError("file fsync failed: " + std::string(std::strerror(saved)));
  }
  if (::close(descriptor) != 0) {
    const auto saved = errno;
    ::unlink(temporary.c_str());
    receiptError("file close failed: " + std::string(std::strerror(saved)));
  }
  return temporary;
}

void writeNewJson(const std::filesystem::path &path,
                  const nlohmann::json &value) {
  const auto temporary = writeTemporaryJson(path, value);
  if (::link(temporary.c_str(), path.c_str()) != 0) {
    const auto saved = errno;
    ::unlink(temporary.c_str());
    receiptError("exclusive publication failed for " + path.string() + ": " +
                 std::strerror(saved));
  }
  if (::unlink(temporary.c_str()) != 0) {
    receiptError("temporary cleanup failed: " + temporary.string() + ": " +
                 std::strerror(errno));
  }
  fsyncDirectory(path.parent_path());
}

void replaceJson(const std::filesystem::path &path,
                 const nlohmann::json &value) {
  const auto temporary = writeTemporaryJson(path, value);
  if (::rename(temporary.c_str(), path.c_str()) != 0) {
    const auto saved = errno;
    ::unlink(temporary.c_str());
    receiptError("atomic replacement failed for " + path.string() + ": " +
                 std::strerror(saved));
  }
  fsyncDirectory(path.parent_path());
}

nlohmann::json progressReceipt(bool mxtf, std::string_view runId,
                               std::string_view protocol,
                               std::uint64_t emitted,
                               bool haveLastData,
                               std::uint64_t streamId,
                               std::uint64_t sequence,
                               std::uint64_t eventNumber,
                               std::uint64_t runNumber) {
  nlohmann::json result{{"schema", kProgressSchema},
                        {"pid", ::getpid()},
                        {"run_id", std::string(runId)},
                        {"protocol", std::string(protocol)},
                        {"data_messages_emitted", emitted},
                        {"last_stream_id", nullptr},
                        {"last_data_sequence", nullptr},
                        {"last_event_number", nullptr},
                        {"last_run_number", nullptr}};
  if (mxtf) result["payload_encoding"] = "mxtf-flatbuffers";
  if (haveLastData) {
    result["last_stream_id"] = streamId;
    result["last_data_sequence"] = sequence;
    result["last_event_number"] = eventNumber;
    result["last_run_number"] = runNumber;
  }
  return result;
}

struct ParsedResource {
  std::string endpoint;
  eic::telescope::streaming::transport::DeliveryMode deliveryMode;
};

ParsedResource parseResource(std::string_view resourceName) {
  std::string_view endpoint;
  auto mode = eic::telescope::streaming::transport::DeliveryMode::pushPull;
  if (resourceName.starts_with(kParentPrefix) || resourceName.starts_with(kMxtfPrefix)) {
    endpoint = resourceName.substr(resourceName.find(':') + 1);
    mode = eic::telescope::streaming::transport::DeliveryMode::acknowledgedRequestReply;
  } else if (resourceName.starts_with(kAcknowledgedResourcePrefix)) {
    endpoint = resourceName.substr(kAcknowledgedResourcePrefix.size());
    mode = eic::telescope::streaming::transport::DeliveryMode::
        acknowledgedRequestReply;
  } else if (resourceName.starts_with(kResourcePrefix)) {
    endpoint = resourceName.substr(kResourcePrefix.size());
  } else {
    throw JException("Unsupported TelescopeZmqEventSource resource");
  }
  if (endpoint.empty()) {
    throw JException("TelescopeZmqEventSourceのZeroMQ endpointが空です");
  }
  return {std::string(endpoint), mode};
}

void insertFrameIntoEvent(
    JEvent &event, std::unique_ptr<podio::Frame> frame,
    std::unordered_map<std::string, std::string> &collectionTypes) {
  const edm4hep::EventHeaderCollection *eventHeaders = nullptr;
  std::size_t rawHitCollections = 0;
  std::vector<std::pair<std::string, std::string>> newCollectionTypes;

  for (const auto &name : frame->getAvailableCollections()) {
    const auto *collection = frame->get(name);
    if (collection == nullptr) {
      throw JException("PODIO collectionが見つかりません: " + name);
    }
    const std::string typeName(collection->getTypeName());
    const auto knownType = collectionTypes.find(name);
    if (knownType != collectionTypes.end() && knownType->second != typeName) {
      throw JException(
          "stream内でPODIO collection型が変化しました: name=" + name +
          ", expected=" + knownType->second + ", actual=" + typeName);
    }
    if (knownType == collectionTypes.end()) {
      newCollectionTypes.emplace_back(name, typeName);
    }
    if (const auto *headers =
            dynamic_cast<const edm4hep::EventHeaderCollection *>(collection)) {
      if (eventHeaders != nullptr || headers->size() != 1) {
        throw JException("ZeroMQ timeframeには1件のEventHeaderが必要です");
      }
      eventHeaders = headers;
      continue;
    }
    if (dynamic_cast<const edm4eic::RawTrackerHitCollection *>(collection) !=
        nullptr) {
      ++rawHitCollections;
      continue;
    }
    throw JException("JEventSourceで未対応のPODIO collection型です: " +
                     std::string(collection->getTypeName()));
  }

  if (eventHeaders == nullptr || rawHitCollections == 0) {
    throw JException(
        "ZeroMQ timeframeにはEventHeaderとRawTrackerHit collectionが必要です");
  }
  for (auto &[name, typeName] : newCollectionTypes) {
    collectionTypes.emplace(std::move(name), std::move(typeName));
  }
  event.SetEventNumber((*eventHeaders)[0].getEventNumber());
  event.SetRunNumber((*eventHeaders)[0].getRunNumber());

  // First transfer the fully validated Frame itself. If a later collection
  // registration throws, JEvent still owns the storage behind every pointer
  // registered so far. If this Insert throws, the unique_ptr retains ownership.
  auto *ownedFrame = frame.get();
  event.Insert(ownedFrame);
  frame.release();

  for (const auto &name : ownedFrame->getAvailableCollections()) {
    const auto *collection = ownedFrame->get(name);
    if (dynamic_cast<const edm4hep::EventHeaderCollection *>(collection) !=
        nullptr) {
      event.InsertCollectionAlreadyInFrame<edm4hep::EventHeader>(collection,
                                                                 name);
    } else {
      event.InsertCollectionAlreadyInFrame<edm4eic::RawTrackerHit>(collection,
                                                                   name);
    }
  }
}

} // namespace

// A single run owns one stream. MXTF v3 enforces timeframeId == sequence.
// Buffer compact records and flush on EOS/close; no per-TF history is retained.
class TelescopeZmqEventSource::Journal {
  std::mutex mutex;
  std::unique_ptr<FILE, decltype(&std::fclose)> out;
  uint64_t streamId{}, emitted{}, finished{};
  bool closed{};
  std::filesystem::path control;
  void drained() {
    flush();
    if (!control.empty())
      writeNewJson(control / "drained.json", {{"pid", ::getpid()}, {"finished", finished},
        {"monotonic_ns", std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count()}});
  }
  void write(const char* stage, uint64_t stream, uint64_t seq, uint64_t tf) {
    if (std::fprintf(out.get(), "%s %ju %ju %ju\n", stage, uintmax_t(stream),
                     uintmax_t(seq), uintmax_t(tf)) < 0)
      throw JException("Cannot write MXTF audit");
  }
  void flush() {
    if (std::fflush(out.get()) != 0) throw JException("Cannot flush MXTF audit");
  }
public:
  explicit Journal(const std::string& path) : out(std::fopen(path.c_str(), "wx"), &std::fclose) {
    if (!out) throw JException("Cannot create MXTF journal");
  }
  void record(const char* stage, uint64_t stream, uint64_t seq, uint64_t tf) {
    std::lock_guard lock(mutex);
    write(stage, stream, seq, tf);
  }
  void emit(uint64_t stream, uint64_t seq, uint64_t tf) {
    std::lock_guard lock(mutex);
    streamId = stream;
    ++emitted;
    write("emitted", stream, seq, tf);
  }
  void finish(uint64_t tf) {
    std::lock_guard lock(mutex);
    write("finished", streamId, tf, tf);
    ++finished;
    if (closed && finished == emitted) drained();
  }
  void closeInput(const std::string& directory) {
    std::lock_guard lock(mutex);
    control = directory;
    closed = true;
    if (finished == emitted) drained();
    else flush();
  }
};

class TelescopeZmqEventSource::ReceiverWorker {
public:
  enum class ItemKind { data, endOfStream, operatorStop, error };

  struct QueuedItem {
    ItemKind kind{ItemKind::data};
    eic::telescope::streaming::transport::ReceivedStreamMessage message{};
    std::optional<eic::telescope::streaming::MosaixTimeframe> timeframe;
    std::exception_ptr error{};
  };

  ReceiverWorker(std::string endpoint,
                 eic::telescope::streaming::transport::TransportOptions options, bool mxtf, Journal* journal,
                 const std::string& control, const std::string& replayDirectory,
                 std::uint32_t wireSegmentTFs)
      : m_control(control), m_journal(journal), m_endpoint(std::move(endpoint)), m_options(std::move(options)),
        m_capacity(m_options.highWaterMark > 0
                       ? static_cast<std::size_t>(m_options.highWaterMark)
                       : 1U) {
    if (!m_control.empty()) {
      if (!mxtf || !m_journal) throw JException("Operator Stop requires audited MXTF");
      m_gate.reset(std::fopen((m_control / "admission.lock").c_str(), "r+"));
      if (!m_gate) throw JException("Cannot open MXTF admission lock");
    }
    if (!replayDirectory.empty()) {
      if (!m_gate) throw JException("MXTF replay requires audited admission control");
      m_replay.emplace(replayDirectory, wireSegmentTFs);
    }
    m_thread = std::thread(&ReceiverWorker::run, this, mxtf);

    std::unique_lock lock(m_mutex);
    m_startedCondition.wait(lock, [this] { return m_started; });
    if (m_startupError != nullptr) {
      const auto error = m_startupError;
      lock.unlock();
      m_thread.join();
      std::rethrow_exception(error);
    }
  }

  ~ReceiverWorker() { stop(); }

  ReceiverWorker(const ReceiverWorker &) = delete;
  ReceiverWorker &operator=(const ReceiverWorker &) = delete;

  std::optional<QueuedItem> waitForItem(std::chrono::milliseconds timeout) {
    std::unique_lock lock(m_mutex);
    if (!m_dataCondition.wait_for(lock, timeout, [this] {
          return !m_queue.empty() || m_workerStopped;
        })) {
      return std::nullopt;
    }
    if (m_queue.empty()) {
      return std::nullopt;
    }
    auto item = std::move(m_queue.front());
    m_queue.pop_front();
    lock.unlock();
    m_spaceCondition.notify_one();
    return item;
  }

  const std::string &boundEndpoint() const { return m_boundEndpoint; }

private:
  bool stopRequested() {
    std::lock_guard lock(m_mutex);
    return m_stopRequested;
  }

  struct AdmissionLock {
    int fd;
    explicit AdmissionLock(FILE* gate) : fd(::fileno(gate)) {
      if (::flock(fd, LOCK_EX)) throw JException("MXTF admission lock failed");
    }
    ~AdmissionLock() { ::flock(fd, LOCK_UN); }
  };

  bool requested() const {
    return m_gate && std::filesystem::exists(m_control / "stop.json");
  }

  // Sole producer. Wait outside the admission lock so Stop also works with
  // a saturated FIFO. The last check and ownership transfer are indivisible
  // with respect to the CLI's atomic publication of stop.json.
  bool admit(QueuedItem item) {
    if (!m_gate) return enqueue(std::move(item));
    std::unique_lock lock(m_mutex);
    while (!m_stopRequested && m_queue.size() >= m_capacity) {
      if (requested()) return false;
      m_spaceCondition.wait_for(lock, std::chrono::milliseconds(20));
    }
    if (m_stopRequested) return false;
    {
      AdmissionLock guard(m_gate.get());
      if (requested()) return false;
      // No spool for rejected DATA or transport re-ACKs. A write failure
      // exits commitMosaixData before FIFO publication and acknowledgement.
      if (m_replay) m_replay->append(item.timeframe.value());
      m_stream = item.message.streamId;
      m_queue.push_back(std::move(item));
      ++m_accepted;
    }
    lock.unlock();
    m_dataCondition.notify_one();
    return true;
  }

  // This marker is internal to the FIFO, never a wire EOS. It occupies one
  // extra control slot and cannot overtake DATA even when the FIFO is full.
  void seal(QueuedItem terminal, bool rejected = false) {
    const bool external = terminal.kind == ItemKind::endOfStream;
    std::lock_guard lock(m_mutex);
    AdmissionLock guard(m_gate.get());
    if (external) m_stream = terminal.message.streamId;
    const bool stopped = requested();
    if (!external && !stopped) throw JException("Unrequested MXTF closure");
    if (!external && m_replay) m_replay->finish();
    writeNewJson(m_control / "boundary.json",
      {{"pid", ::getpid()}, {"run_id", m_control.filename().string()},
       {"reason", stopped ? "operator_stop" : "external_eos"},
       {"external_eos_received", external}, {"accepted", m_accepted},
       {"stream_id", m_stream}, {"queued_at_close", m_queue.size()},
       {"capacity", m_capacity}, {"unaccepted_data", rejected}});
    m_queue.push_back(std::move(terminal));
    m_dataCondition.notify_one();
  }

  bool enqueue(QueuedItem item) {
    std::unique_lock lock(m_mutex);
    m_spaceCondition.wait(lock, [this] {
      return m_stopRequested || m_queue.size() < m_capacity;
    });
    if (m_stopRequested) {
      return false;
    }
    m_queue.push_back(std::move(item));
    lock.unlock();
    m_dataCondition.notify_one();
    return true;
  }

  void markStopped() {
    {
      std::lock_guard lock(m_mutex);
      m_workerStopped = true;
    }
    m_dataCondition.notify_all();
    m_spaceCondition.notify_all();
  }

  void run(bool mxtf) noexcept {
    using namespace eic::telescope::streaming::transport;
    if (mxtf) receive<MosaixZmqReceiver>();
    else receive<TimeframeReceiver>();
  }

  template <typename Receiver>
  void receive() noexcept {
    using namespace eic::telescope::streaming::transport;
    std::unique_ptr<Receiver> receiver;
    try {
      receiver = std::make_unique<Receiver>(m_endpoint, m_options);
      if constexpr (std::is_same_v<Receiver, MosaixZmqReceiver>) {
        if (m_journal) receiver->onRepeatedAck([this](uint64_t stream, uint64_t seq) {
          m_journal->record("reack", stream, seq, seq);
        });
      }
      {
        std::lock_guard lock(m_mutex);
        m_boundEndpoint = receiver->boundEndpoint();
        m_started = true;
      }
      m_startedCondition.notify_one();
    } catch (...) {
      {
        std::lock_guard lock(m_mutex);
        m_startupError = std::current_exception();
        m_started = true;
        m_workerStopped = true;
      }
      m_startedCondition.notify_one();
      m_dataCondition.notify_all();
      return;
    }

    try {
      while (!stopRequested()) {
        QueuedItem item;
        if (requested()) {
          item.kind = ItemKind::operatorStop;
          seal(std::move(item));
          break;
        }
        try {
          if constexpr (std::is_same_v<Receiver, MosaixZmqReceiver>) {
            auto decoded = receiver->receivePending();
            // Queue only the decoded hits and transport identity.
            item.message = std::move(decoded.wire);
            std::vector<std::uint8_t>().swap(item.message.payload);
            item.timeframe = std::move(decoded.timeframe);
          } else {
            item.message = receiver->receiveNext();
          }
        } catch (const TransportTimeout &) {
          continue;
        }
        const bool isEnd = item.message.kind == StreamMessageKind::endOfStream;
        item.kind = isEnd ? ItemKind::endOfStream : ItemKind::data;
        if constexpr (std::is_same_v<Receiver, MosaixZmqReceiver>) {
          if (!isEnd) {
            const auto stream = item.message.streamId;
            const auto seq = item.message.sequence;
            const auto tf = item.timeframe->timeframeId;
            if (!commitMosaixData([&] { return admit(std::move(item)); },
                                  [&] {
#ifdef MOSAIX_STOP_TEST_ONLY
                                    stopTestBarrier("before_ack", seq);
#endif
                                    receiver->acknowledgeLast();
                                  },
                                  [&](const char* stage) {
                                    if (m_journal) m_journal->record(stage, stream, seq, tf);
                                  })) {
              if (!stopRequested()) {
                QueuedItem end;
                end.kind = ItemKind::operatorStop;
                seal(std::move(end), true);
              }
              break;
            }
            continue;
          }
          // Publish EOS to JANA only if the transport reply succeeded.
#ifdef MOSAIX_STOP_TEST_ONLY
          stopTestBarrier("received_eos", 0);
#endif
          if (m_replay) m_replay->finish();
          receiver->acknowledgeLast();
          if (m_gate) {
            seal(std::move(item));
            break;
          }
        }
        if (!enqueue(std::move(item)) || isEnd) {
          break;
        }
      }
    } catch (...) {
      if (!stopRequested()) {
        QueuedItem item;
        item.kind = ItemKind::error;
        item.error = std::current_exception();
        (void)enqueue(std::move(item));
      }
    }

    // The receiver and its ZeroMQ socket are both destroyed in this worker
    // thread, the same thread that created and used them.
    receiver.reset();
    markStopped();
  }

  void stop() {
    {
      std::lock_guard lock(m_mutex);
      m_stopRequested = true;
    }
    m_dataCondition.notify_all();
    m_spaceCondition.notify_all();
    if (m_thread.joinable()) {
      m_thread.join();
    }
  }

  std::filesystem::path m_control;
  std::unique_ptr<FILE, decltype(&std::fclose)> m_gate{nullptr, &std::fclose};
  std::optional<eic::telescope::streaming::MosaixReplayJournal> m_replay;
  uint64_t m_accepted{};
  nlohmann::json m_stream = nullptr;
  Journal* m_journal;
  std::string m_endpoint;
  eic::telescope::streaming::transport::TransportOptions m_options;
  std::size_t m_capacity;
  std::mutex m_mutex;
  std::condition_variable m_startedCondition;
  std::condition_variable m_dataCondition;
  std::condition_variable m_spaceCondition;
  std::deque<QueuedItem> m_queue;
  std::thread m_thread;
  std::string m_boundEndpoint;
  std::exception_ptr m_startupError;
  bool m_started{};
  bool m_stopRequested{};
  bool m_workerStopped{};
};

TelescopeZmqEventSource::TelescopeZmqEventSource(
    std::string resourceName, JApplication *application,
    std::unique_ptr<telescope::GeometryAlignmentService> alignment)
    : JEventSource(std::move(resourceName), application),
      m_alignment(std::move(alignment)) {
  m_mxtf = std::string_view(GetResourceName()).starts_with(kMxtfPrefix);
  if (m_mxtf || std::string_view(GetResourceName()).starts_with(kParentPrefix)) {
    if (m_alignment)
      throw JException("SVT alignment requires an event-level source");
    SetLevel(JEventLevel::Timeslice);
  }
  if (m_mxtf) EnableFinishEvent();
  SetTypeName("TelescopeZmqEventSource");
  SetPrefix("telescope_zmq_source");
  SetCallbackStyle(CallbackStyle::ExpertMode);
}

TelescopeZmqEventSource::~TelescopeZmqEventSource() = default;

void TelescopeZmqEventSource::publishMosaixState(uint64_t sequence) {
  if (m_alignmentVersion) {
    m_active = std::move(m_approved);
    m_active["status"] = "applied";
    m_active["applied"] = true;
    m_active["applied_unix_ns"] = std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
  }
  m_active["version"] = m_alignmentVersion;
  m_active["pid"] = ::getpid();
  if (!m_policyHash.empty()) m_active["quality_policy_sha256"] = m_policyHash;
  m_active["first_sequence"] = sequence;
  m_active["snapshot_sha256"] = telescope::mosaixSnapshot(m_alignmentIdentity, m_alignmentVersion, m_liveTransforms);
  if (m_managed) {
    // Complete absolute overrides plus the immutable base compact define the whole geometry.
    m_history.push_back({m_liveTransforms, m_active.at("cumulative_mm"),
                         m_active.value("rotation_history_rad", nlohmann::json::array()),
                         m_active.at("snapshot_sha256").get<std::string>()});
    if (m_active.contains("restore_version")) {
      m_active["rollback_unix_ns"] = m_active.at("applied_unix_ns");
      m_active["rollback_sequence"] = sequence;
    }
  }
  replaceJson(m_mailboxPath/("v"+std::to_string(m_alignmentVersion)+".json"), m_active);
  replaceJson(m_mailboxPath/"active.json", m_active);
}

void TelescopeZmqEventSource::restoreMosaix(const nlohmann::json& request,
                                            telescope::SensorTransforms& transforms) {
  using Json = nlohmann::json;
  if (!m_managed || !m_alignmentVersion || request.at("parent_version") != m_alignmentVersion ||
      request.at("policy_sha256") != m_policyHash || request.at("applied") != false ||
      !request.at("restore_version").is_number_unsigned())
    throw std::invalid_argument("Invalid rollback parent or policy");
  for (auto key : {"run_id","run_number","identity","snapshot_sha256"})
    if (request.at(key) != m_active.at(key))
      throw std::invalid_argument("Stale rollback identity");
  const auto target = request.at("restore_version").get<uint64_t>();
  const auto& saved = m_history.at(target);
  const auto report = m_mailboxPath/("post-v"+std::to_string(m_alignmentVersion)+".json");
  const auto evidence = Json::parse(std::ifstream(report));
  if (*m_measured && (evidence.at("policy_sha256") != m_policyHash ||
                      evidence.at("snapshot_sha256") != m_active.at("snapshot_sha256") ||
                      evidence.at("decision").at("status") != "rollback" ||
                      evidence.at("decision").at("holdout_validated") != true))
    throw std::invalid_argument("Missing measured rollback validation");
  auto original = request;
  original.erase("post_sha256");
  if (target >= m_alignmentVersion || request.at("restore_snapshot_sha256") != saved.hash ||
      telescope::mosaixSnapshot(m_alignmentIdentity, target, saved.transforms) != saved.hash ||
      request.at("post_sha256") != telescope::alignmentFileDigest(report.string()) ||
      evidence.at("rollback") != original || evidence.at("state") != "degraded" ||
      evidence.at("last_good_version") != target || evidence.at("sufficient") != true ||
      evidence.at("degradation").empty() || m_active.at("parent_version") != target)
    throw std::invalid_argument("Unverified rollback evidence");
  if (target != 0) {
    const auto prior = m_mailboxPath/("post-v"+std::to_string(target)+".json");
    const auto good = Json::parse(std::ifstream(prior));
    if (good.at("confirmed") != true || good.at("snapshot_sha256") != saved.hash ||
        good.at("version") != target || evidence.at("prior_sha256") != telescope::alignmentFileDigest(prior.string()))
      throw std::invalid_argument("Unconfirmed restore point");
  }
  transforms = saved.transforms;
  m_approved = request;
  m_approved["parent_snapshot_sha256"] = request.at("snapshot_sha256");
  m_approved["cumulative_mm"] = saved.cumulative;
  m_approved["rotation_history_rad"] = saved.rotations;
}

void TelescopeZmqEventSource::pollValidatedAlignment(std::uint64_t sequence) {
  if (m_mailboxPath.empty()) return;
  if (*m_measured && std::filesystem::exists(std::filesystem::path(*m_controlDir)/"stop.json"))
    return;
#ifdef MOSAIX_ROLLBACK_TEST_ONLY
  // Only the separately built test plugin can simulate a displaced layer.
  if (m_managed && m_alignmentVersion == 1 && std::filesystem::exists(m_mailboxPath/"test-displacement")) {
    auto displaced = m_liveTransforms;
    for (int tile=0; tile<12; ++tile)
      displaced.at(eic::telescope::streaming::mosaixCellID(2,tile,0,0)).translation().y() += .006;
    if (!m_alignment->schedule(1, 2, sequence, displaced)) throw JException("Fault fixture failed");
    m_approved = {{"schema","isolated-test-displacement"},{"parent_version",1},
                  {"parent_snapshot_sha256",m_active.at("snapshot_sha256")}};
    for (auto key : {"identity","run_id","run_number","cumulative_mm","rotation_history_rad"}) m_approved[key] = m_active.at(key);
    auto& y = m_approved["cumulative_mm"]["2"][1];
    y = y.get<double>() + .006;
    m_liveTransforms = std::move(displaced);
    m_alignmentVersion = 2;
    return;
  }
#endif
  const auto candidatePath = m_mailboxPath / ("parent-" + std::to_string(m_alignmentVersion) + ".json");
  std::ifstream input(candidatePath);
  if (!input) return;
  auto transforms = m_liveTransforms;
  try {
    const auto candidate = nlohmann::json::parse(input);
    if (m_managed && candidate.at("schema") == "mosaix-rollback-v1") {
      restoreMosaix(candidate, transforms);
    } else {
      if (GetLevel() == JEventLevel::Timeslice) {
        if (m_managed && m_alignmentVersion) {
          const auto post = nlohmann::json::parse(std::ifstream(
              m_mailboxPath/("post-v"+std::to_string(m_alignmentVersion)+".json")));
          if (post.at("confirmed") != true || post.at("snapshot_sha256") != m_active.at("snapshot_sha256"))
            throw std::invalid_argument("Parent not confirmed after application");
        }
        m_approved = telescope::verifyMosaixApproval(candidate, m_active, m_mailboxPath,
                                                    m_batchesPath, *m_allowWarnings, m_policyHash, *m_measured);
      } else if (candidate.at("schema") != "telescope-validated-alignment-v1" ||
          candidate.at("run_id") != *m_runId || candidate.at("validated") != true ||
          candidate.at("identity") != m_alignmentIdentity ||
          !candidate.at("parent_version").is_number_unsigned() ||
          candidate.at("parent_version") != m_alignmentVersion)
        throw std::invalid_argument("Invalid candidate identity");
      const auto& corrections = candidate.at("corrections");
      if (!corrections.is_array() || corrections.empty())
        throw std::invalid_argument("Missing sensor corrections");
      const auto geometry = algorithms::ActsSvc::instance().acts_geometry_provider();
      std::set<std::uint64_t> seen;
      // Freeze all pivots before changing any tile. Approval verified layer-major order.
      std::vector<Acts::Vector3> pivots;
      const bool mosaix = GetLevel() == JEventLevel::Timeslice;
      if (mosaix) {
        for (int layer : telescope::mosaixTargets(m_alignmentIdentity)) {
          auto& pivot = pivots.emplace_back();
          pivot.setZero();
          for (int tile=0; tile<12; ++tile) {
            auto id = eic::telescope::streaming::mosaixCellID(layer,tile,0,0);
            auto* element = dynamic_cast<const telescope::AlignedDD4hepDetectorElement*>(
                geometry->surfaceMap().at(id)->surfacePlacement());
            if (!element) throw std::invalid_argument("Missing MOSAIX detector element");
            pivot += transforms.try_emplace(id, element->nominalTransform()).first->second.translation();
          }
          pivot /= 12.;
        }
      }
      size_t index = 0;
      for (const auto& correction : corrections) {
        const auto volume = correction.at("volume_id").get<std::uint64_t>();
        if (GetLevel() == JEventLevel::Timeslice && (volume & 255U) != kMosaixSystem)
          throw std::invalid_argument("Candidate correction is outside MOSAIX");
        const auto shift = correction.at("translation_mm").get<std::array<double,3>>();
        const auto rotation = correction.at("rotation_vector_rad").get<std::array<double,3>>();
        const Eigen::Map<const Acts::Vector3> t(shift.data()), r(rotation.data());
        const auto* element = dynamic_cast<const telescope::AlignedDD4hepDetectorElement*>(
            geometry->surfaceMap().at(volume)->surfacePlacement());
        if (!element || !seen.insert(volume).second || !t.allFinite() ||
            !r.allFinite() || !std::isfinite(r.norm()))
          throw std::invalid_argument("Invalid candidate sensor correction");
        auto& transform = transforms.try_emplace(volume, element->nominalTransform()).first->second;
        if (r.norm() != 0.) {
          const Eigen::AngleAxisd turn(r.norm(), r.normalized());
          if (mosaix) {
            const auto& pivot = pivots.at(index/12);
            transform.translation() = (pivot + turn * (transform.translation()-pivot)).eval();
          }
          transform.linear() = (turn * transform.linear()).eval();
        }
        transform.translation() += t;
        ++index;
        if (!transform.matrix().allFinite())
          throw std::invalid_argument("Non-finite candidate transform");
      }
    }
  } catch (const std::exception& error) {
    if (GetLevel() == JEventLevel::Timeslice) {
      auto path = m_mailboxPath/("rejection-"+std::to_string(m_rejections++));
      std::filesystem::rename(candidatePath, path.string()+".input");
      replaceJson(path.string()+".json", {{"status","rejected"},{"version",m_alignmentVersion},
                  {"sequence",sequence},{"reason",error.what()},{"applied",false}});
      LOG_WARN(GetLogger()) << "Rejected MOSAIX candidate: " << error.what() << LOG_END;
      return;
    }
    const auto rejected = candidatePath.string() + ".rejected";
    std::filesystem::create_hard_link(candidatePath, rejected);
    std::filesystem::remove(candidatePath);
    LOG_WARN(GetLogger()) << "Rejected alignment candidate: " << error.what() << LOG_END;
    return;
  }
  const auto next = m_alignmentVersion + 1;
  if (!m_alignment->schedule(m_alignmentVersion, next, sequence, transforms))
    throw JException("Validated alignment transition could not be scheduled");
  m_liveTransforms = std::move(transforms);
  m_alignmentVersion = next;
}

void TelescopeZmqEventSource::Open() {
  if (*m_measured && (!m_mxtf || *m_simulation || *m_allowWarnings || (*m_controlDir).empty() ||
                      (*m_qualityPolicy).empty() || (*m_alignmentMailbox).empty()))
    throw JException("Measured alignment requires MXTF Run Control, a policy and a dedicated mailbox");
  if (*m_alignmentVolume || !(*m_alignmentPlan).empty() || !(*m_alignmentMailbox).empty()) {
    const bool mosaix = GetLevel() == JEventLevel::Timeslice;
    const auto alignmentParameter = mosaix ? "MosaixSplitting:eventAlignment"
                                          : "TelescopeTracking:eventAlignment";
    bool eventAlignment = false;
    GetApplication()->SetDefaultParameter(alignmentParameter, eventAlignment);
    if (!eventAlignment) {
      throw JException("Alignment requires %s=true", alignmentParameter);
    }
    if (m_alignment || !std::isfinite(*m_alignmentY) ||
        (*m_alignmentVolume && (!(*m_alignmentPlan).empty() ||
                                (*m_alignmentVolume & 255U) != (mosaix ? kMosaixSystem : 31U)))) {
      throw JException("Invalid alignment configuration");
    }
    if (!(*m_alignmentMailbox).empty()) {
      if (*m_alignmentVolume || !(*m_alignmentPlan).empty() || (*m_runId).empty())
        throw JException("Alignment mailbox requires a run ID and no startup correction plan");
      if (mosaix) {
        auto& params = *GetApplication()->GetJParameterManager();
        if ((!*m_simulation && !*m_measured) || !params.GetParameterValue<bool>("MosaixMille:versioned"))
          throw JException("MOSAIX mailbox requires explicit measured or simulation mode and versioned Mille");
        m_batchesPath = std::filesystem::absolute(params.GetParameterValue<std::string>("MosaixMille:output"));
        m_alignmentIdentity = telescope::mosaixIdentity(*GetApplication(), true);
        if (!(*m_qualityPolicy).empty()) {
          m_policyHash = telescope::alignmentFileDigest(*m_qualityPolicy);
          const auto policy = nlohmann::json::parse(std::ifstream(*m_qualityPolicy));
          m_managed = policy.contains("lifecycle");
          if (*m_measured && (!m_managed || policy.at("schema") != "mosaix-measured-quality-v1"))
            throw JException("Measured alignment requires a measured lifecycle policy");
        }
      } else {
        m_alignmentIdentity = telescope::runAlignmentIdentity(*GetApplication());
      }
      m_mailboxPath = std::filesystem::absolute(*m_alignmentMailbox);
      if (!std::filesystem::create_directory(m_mailboxPath))
        throw JException("Alignment mailbox must be a new directory");
      if (!mosaix) replaceJson(m_mailboxPath/"active.json", {{"run_id",*m_runId},{"version",0},{"identity",m_alignmentIdentity}});
    }
    const auto geometry = algorithms::ActsSvc::instance().acts_geometry_provider();
    telescope::SensorTransforms transforms;
    auto addUpdate = [&](std::uint64_t sequence, std::uint64_t volume,
                         const Acts::Vector3& translation, const Acts::Vector3& rotation) {
      if ((!m_alignmentUpdates.empty() && sequence <= m_alignmentUpdates.back().firstSequence) ||
          (mosaix && (volume & 255U) != kMosaixSystem) ||
          !translation.allFinite() || !rotation.allFinite() || !std::isfinite(rotation.norm())) {
        throw JException("Invalid alignment update");
      }
      const auto* surface = geometry->surfaceMap().at(volume);
      const auto* element = dynamic_cast<const telescope::AlignedDD4hepDetectorElement*>(
          surface->surfacePlacement());
      if (!element) {
        throw JException("Alignment requires the patched EICrecon geometry provider");
      }
      auto& moved = transforms.try_emplace(volume, element->nominalTransform()).first->second;
      moved.translation() += translation;
      const double angle = rotation.norm();
      if (angle != 0.) {
        moved.linear() = (Eigen::AngleAxisd(angle, rotation / angle) * moved.linear()).eval();
      }
      if (!moved.matrix().allFinite()) {
        throw JException("Invalid composed alignment transform");
      }
      m_alignmentUpdates.push_back({sequence, transforms});
    };
    if (*m_alignmentVolume) {
      addUpdate(*m_alignmentBoundary, *m_alignmentVolume, {0., *m_alignmentY, 0.},
                Acts::Vector3::Zero());
    } else if (!(*m_alignmentPlan).empty()) {
      std::ifstream input(*m_alignmentPlan);
      const auto plan = nlohmann::json::parse(input);
      if (!plan.is_array() || plan.empty()) {
        throw JException("Alignment plan must contain ordered updates");
      }
      for (const auto& update : plan) {
        if (!update.at("first_sequence").is_number_unsigned() ||
            !update.at("volume_id").is_number_unsigned()) {
          throw JException("Alignment sequence and volume must be unsigned integers");
        }
        const auto shift = update.at("translation_mm").get<std::array<double, 3>>();
        const auto rotation = update.at("rotation_vector_rad").get<std::array<double, 3>>();
        addUpdate(update.at("first_sequence").get<std::uint64_t>(),
                  update.at("volume_id").get<std::uint64_t>(),
                  Eigen::Map<const Acts::Vector3>(shift.data()),
                  Eigen::Map<const Acts::Vector3>(rotation.data()));
      }
    }
    m_alignment = std::make_unique<telescope::GeometryAlignmentService>(
        telescope::SensorTransforms{});
  }
  const auto resource = parseResource(GetResourceName());
  m_endpoint = resource.endpoint;
  m_protocol = resource.deliveryMode ==
                       eic::telescope::streaming::transport::DeliveryMode::
                           acknowledgedRequestReply
                   ? "ack-v3"
                   : "legacy-v1/v2";
  try {
    m_readyPath = receiptPath(*m_readyFile, "ready_file");
    m_eosPath = receiptPath(*m_eosFile, "eos_file");
    m_progressPath = receiptPath(*m_progressFile, "progress_file");
    if ((!m_readyPath.empty() || !m_eosPath.empty() ||
         !m_progressPath.empty()) &&
        (*m_runId).empty()) {
      throw std::runtime_error(
          "telescope_zmq_source:run_id is required when receipts are enabled");
    }
    if ((!m_readyPath.empty() && m_readyPath == m_eosPath) ||
        (!m_readyPath.empty() && m_readyPath == m_progressPath) ||
        (!m_eosPath.empty() && m_eosPath == m_progressPath)) {
      throw std::runtime_error("ready_file, eos_file and progress_file must differ");
    }
    if (*m_progressIntervalEvents <= 0) {
      throw std::runtime_error("progress_interval_events must be positive");
    }
  } catch (const std::exception &error) {
    throw JException("ZeroMQ EventSource receipt設定が不正です: " +
                     std::string(error.what()));
  }
  eic::telescope::streaming::transport::TransportOptions options;
  options.timeout = std::chrono::milliseconds(*m_timeoutMs);
  options.maxPayloadBytes = *m_maxPayloadBytes;
  options.highWaterMark = *m_highWaterMark;
  options.deliveryMode = resource.deliveryMode;
  try {
    if (m_mxtf)
      eic::telescope::streaming::validateMosaixConversionOptions({*m_runNumber, *m_windowPs});
    if (m_mxtf && !(*m_auditFile).empty())
      m_journal = std::make_unique<Journal>(*m_auditFile);
    m_receiver = std::make_unique<ReceiverWorker>(m_endpoint, options, m_mxtf, m_journal.get(),
                                                  *m_controlDir, *m_replayDirectory, *m_wireSegmentTFs);
  } catch (const std::exception &error) {
    throw JException("ZeroMQ受信threadの開始に失敗しました: " +
                     std::string(error.what()));
  }
  m_collectionTypes.clear();
  m_dataMessagesEmitted = 0;
  m_lastStreamId = 0;
  m_lastDataSequence = 0;
  m_lastEventNumber = 0;
  m_lastRunNumber = 0;
  m_haveLastData = false;
  m_finished = false;
  if (!m_progressPath.empty() || !m_readyPath.empty()) {
    const auto advertised = (*m_advertisedEndpoint).empty()
                                ? m_receiver->boundEndpoint()
                                : *m_advertisedEndpoint;
    try {
      if (!m_progressPath.empty()) {
        writeNewJson(m_progressPath,
                     progressReceipt(m_mxtf, *m_runId, m_protocol, 0, false, 0, 0, 0,
                                     0));
      }
      if (!m_readyPath.empty()) {
        auto ready = withPayloadCompatibility(GetLevel() == JEventLevel::Timeslice, m_mxtf,
                {{"schema", kReadySchema},
                 {"pid", ::getpid()},
                 {"run_id", *m_runId},
                 {"protocol", m_protocol},
                 {"bound_endpoint", m_receiver->boundEndpoint()},
                 {"advertised_endpoint", advertised},
                 {"poll_timeout_ms", *m_timeoutMs},
                 {"max_payload_bytes", *m_maxPayloadBytes},
                 {"high_water_mark", *m_highWaterMark}});
        if (m_mxtf) {
          ready["run_number"] = *m_runNumber;
          ready["integration_window_ps"] = *m_windowPs;
        }
        writeNewJson(m_readyPath, ready);
      }
    } catch (const std::exception &error) {
      m_receiver.reset();
      throw JException("ZeroMQ receiver status receiptの公開に失敗しました: " +
                       std::string(error.what()));
    }
  }
  LOG_INFO(GetLogger()) << "ZeroMQ JEventSourceを開始しました: "
                        << m_receiver->boundEndpoint() << ", protocol="
                        << m_protocol
                        << LOG_END;
}

void TelescopeZmqEventSource::FinishEvent(JEvent &event) {
  if (m_journal && event.GetLevel() == JEventLevel::Timeslice)
    m_journal->finish(event.GetEventNumber());
}

void TelescopeZmqEventSource::Close() {
  m_receiver.reset();
  if (m_journal && !m_finished) m_journal->closeInput("");
  LOG_INFO(GetLogger()) << "ZeroMQ JEventSourceを終了しました" << LOG_END;
}

JEventSource::Result TelescopeZmqEventSource::Emit(JEvent &event) {
  if (m_finished) {
    return Result::FailureFinished;
  }
  if (m_receiver == nullptr) {
    throw JException("ZeroMQ JEventSourceがOpenされていません");
  }

#ifdef MOSAIX_STOP_TEST_ONLY
  stopTestBarrier("before_pop", m_dataMessagesEmitted);
#endif
  auto item = m_receiver->waitForItem(std::chrono::milliseconds(*m_timeoutMs));
  if (!item.has_value()) {
    return Result::FailureTryAgain;
  }

  if (item->kind == ReceiverWorker::ItemKind::error) {
    try {
      std::rethrow_exception(item->error);
    } catch (const std::exception &error) {
      throw JException("ZeroMQ streamの受信に失敗しました: " +
                       std::string(error.what()));
    } catch (...) {
      throw JException("ZeroMQ streamの受信に失敗しました: 不明な例外");
    }
  }
  const bool operatorEnd = item->kind == ReceiverWorker::ItemKind::operatorStop;
  if (operatorEnd || item->kind == ReceiverWorker::ItemKind::endOfStream) {
    if (!operatorEnd && item->message.sequence != m_dataMessagesEmitted) {
      throw JException(
          "ZeroMQ EOS sequenceとJEventへ変換済みDATA数が一致しません: sequence=" +
          std::to_string(item->message.sequence) + ", emitted=" +
          std::to_string(m_dataMessagesEmitted));
    }
    if ((!operatorEnd || *m_measured) && !m_mailboxPath.empty() && !m_active.is_null()) {
      m_active["eos"] = true;
      replaceJson(m_mailboxPath/"active.json", m_active);
    }
    if (!m_progressPath.empty() || !m_eosPath.empty()) {
      const auto advertised = (*m_advertisedEndpoint).empty()
                                  ? m_receiver->boundEndpoint()
                                  : *m_advertisedEndpoint;
      try {
        if (!m_progressPath.empty()) {
          replaceJson(m_progressPath,
                      progressReceipt(m_mxtf, *m_runId, m_protocol,
                                      m_dataMessagesEmitted, m_haveLastData,
                                      m_lastStreamId, m_lastDataSequence,
                                      m_lastEventNumber, m_lastRunNumber));
        }
        if (!operatorEnd && !m_eosPath.empty()) {
          writeNewJson(
              m_eosPath,
              withPayloadCompatibility(GetLevel() == JEventLevel::Timeslice, m_mxtf,
                  {{"schema", kEosSchema},
                   {"pid", ::getpid()},
                   {"run_id", *m_runId},
                   {"protocol", m_protocol},
                   {"bound_endpoint", m_receiver->boundEndpoint()},
                   {"advertised_endpoint", advertised},
                   {"stream_id", item->message.streamId},
                   {"eos_sequence", item->message.sequence},
                   {"data_messages_emitted", m_dataMessagesEmitted}}));
        }
      } catch (const std::exception &error) {
        throw JException("ZeroMQ EOS status receiptの公開に失敗しました: " +
                         std::string(error.what()));
      }
    }
    if (!(*m_controlDir).empty())
      writeNewJson(std::filesystem::path(*m_controlDir) / "input_end.json",
                   {{"pid", ::getpid()}, {"emitted", m_dataMessagesEmitted}});
    if (m_journal) m_journal->closeInput(*m_controlDir);
    m_finished = true;
    if (operatorEnd) {
      LOG_INFO(GetLogger()) << "Operator Stop: emitted " << m_dataMessagesEmitted << " MXTF" << LOG_END;
      return Result::FailureFinished;
    }
    LOG_INFO(GetLogger()) << "ZeroMQ streamのEOSを受信しました: stream_id="
                          << item->message.streamId
                          << ", sequence=" << item->message.sequence << LOG_END;
    return Result::FailureFinished;
  }

  auto received = std::move(item->message);

  try {
    using namespace eic::telescope::streaming;
    const bool parent = GetLevel() == JEventLevel::Timeslice;
    std::size_t rawHitObjects;
    std::unique_ptr<MosaixTimeframeInfo> info;
    std::unique_ptr<podio::Frame> frame;
    if (m_mxtf) {
      auto converted = convertMosaixTimeframe(item->timeframe.value(),
                                               {*m_runNumber, *m_windowPs});
      rawHitObjects = converted.info.hits.size();
      frame = std::make_unique<podio::Frame>(std::move(converted.frame));
      info = std::make_unique<MosaixTimeframeInfo>(std::move(converted.info));
    } else {
      if (received.encoding != transport::PayloadEncoding::telescopeFlatBuffer)
        throw std::runtime_error("DATA payload encodingがETFBではありません");
      auto decoded = deserializeTimeframe(received.payload);
      if (decoded.metadata.category != "events")
        throw std::runtime_error("PODIO categoryがeventsではありません");
      if (parent != decoded.parent.has_value() ||
          (parent && decoded.metadata.sourceEntry != received.sequence))
        throw std::runtime_error("MOSAIX Timeslice resource or TF sequence mismatch");
      rawHitObjects = decoded.metadata.rawTrackerHitObjects;
      frame = std::make_unique<podio::Frame>(std::move(decoded.frame));
      if (decoded.parent)
        info = std::make_unique<MosaixTimeframeInfo>(std::move(*decoded.parent));
    }
    insertFrameIntoEvent(event, std::move(frame), m_collectionTypes);
    if (info) {
      event.Insert(info.get());
      info.release();
    }
    if (m_alignment) {
      std::optional<AlignmentUpdate> due;
      auto version = m_alignmentVersion;
      while (!m_alignmentUpdates.empty() &&
             received.sequence >= m_alignmentUpdates.front().firstSequence) {
        due = std::move(m_alignmentUpdates.front());
        m_alignmentUpdates.pop_front();
        ++version;
      }
      if (due) {
        if (!m_alignment->schedule(m_alignmentVersion, version, due->firstSequence,
                                   std::move(due->transforms))) {
          throw JException("Could not schedule alignment update");
        }
        m_alignmentVersion = version;
      }
      const auto priorVersion=m_alignmentVersion;
      if (parent && !m_mailboxPath.empty()) {
        if (m_active.is_null()) {
          m_active = {{"run_id",*m_runId},{"run_number",event.GetRunNumber()},
                      {"identity",m_alignmentIdentity},{"eos",false},{"cumulative_mm",nlohmann::json::object()}};
          const auto layers = mosaix_layers::configured(GetApplication()->GetJParameterManager());
          for (unsigned layer = 0; layer < layers; ++layer)
            m_active["cumulative_mm"][std::to_string(layer)] = {0.,0.,0.};
          publishMosaixState(received.sequence);
        } else if (m_active.at("run_number") != event.GetRunNumber()) {
          throw JException("MOSAIX mailbox cannot span multiple runs");
        }
      }
      pollValidatedAlignment(received.sequence);
      auto assignment = std::make_unique<telescope::GeometryAlignmentService::Assignment>(
          m_alignment->accept(received.sequence));
      event.Insert(assignment.get(), parent ? telescope::kMosaixAlignmentAssignment : "");
      assignment.release();
      if (parent && !m_mailboxPath.empty() && priorVersion != m_alignmentVersion) {
        publishMosaixState(received.sequence);
      } else if (!m_mailboxPath.empty() && priorVersion!=m_alignmentVersion) {
        replaceJson(m_mailboxPath/"active.json", {{"run_id",*m_runId},
          {"version",m_alignmentVersion},{"first_sequence",received.sequence},
          {"identity",m_alignmentIdentity},{"applied_unix_ns",std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::system_clock::now().time_since_epoch()).count()}});
      }
    }
    if (parent) {
      if (auto stats = mosaix::monitoring::RunStatistics::get(GetApplication())) {
        stats->change(event.GetRunNumber(), [&](auto& run) {
          ++run.received;
          if (run.version != m_alignmentVersion) {
            if (m_active.contains("restore_version")) ++run.rollbacks;
            else ++run.updates;
            run.version = m_alignmentVersion;
          }
        });
      }
    }
    ++m_dataMessagesEmitted;
    m_lastStreamId = received.streamId;
    m_lastDataSequence = received.sequence;
    m_lastEventNumber = event.GetEventNumber();
    m_lastRunNumber = event.GetRunNumber();
    m_haveLastData = true;
    if (!m_progressPath.empty() &&
        (m_dataMessagesEmitted == 1 ||
         m_dataMessagesEmitted %
                 static_cast<std::uint64_t>(*m_progressIntervalEvents) ==
             0)) {
      replaceJson(m_progressPath,
                  progressReceipt(m_mxtf, *m_runId, m_protocol,
                                  m_dataMessagesEmitted, m_haveLastData,
                                  m_lastStreamId, m_lastDataSequence,
                                  m_lastEventNumber, m_lastRunNumber));
    }
    LOG_DEBUG(GetLogger())
        << "ZeroMQ timeframeをJEventへ変換しました: stream_id="
        << received.streamId << ", sequence=" << received.sequence
        << ", event=" << event.GetEventNumber()
        << ", run=" << event.GetRunNumber()
        << ", RawTrackerHits=" << rawHitObjects << LOG_END;
    if (m_journal)
      m_journal->emit(received.streamId, received.sequence, item->timeframe->timeframeId);
    return Result::Success;
  } catch (const std::exception &error) {
    throw JException("ZeroMQ timeframeのJEvent変換に失敗しました: " +
                     std::string(error.what()));
  }
}

std::string TelescopeZmqEventSource::GetDescription() {
  return "Telescope FlatBuffers over ZeroMQ v1/v2 or acknowledged v3";
}

template <>
double JEventSourceGeneratorT<TelescopeZmqEventSource>::CheckOpenable(
    std::string resourceName) {
  const std::string_view resource(resourceName);
  return resource.starts_with(kMxtfPrefix) || resource.starts_with(kParentPrefix) || resource.starts_with(kResourcePrefix) ||
                 resource.starts_with(kAcknowledgedResourcePrefix)
             ? 1.0
             : 0.0;
}
