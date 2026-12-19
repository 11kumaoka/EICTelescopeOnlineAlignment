#include "MosaixZmqTransport.h"
#include "MosaixQueueCommit.h"
#include "MosaixTimeframe_generated.h"

#include <zmq.hpp>

#include <array>
#include <cstring>
#include <future>
#include <iostream>

namespace {
using namespace eic::telescope::streaming;
using namespace eic::telescope::streaming::transport;
using Bytes = std::vector<std::uint8_t>;
constexpr auto endpoint = "tcp://127.0.0.1:*";
constexpr std::uint64_t stream = 0x123456789abcdef0ULL;

static_assert(static_cast<int>(PayloadEncoding::telescopeFlatBuffer) == 1);
static_assert(static_cast<int>(PayloadEncoding::milleRecordFlatBuffer) == 2);
static_assert(static_cast<int>(PayloadEncoding::mosaixTimeframeFlatBuffer) == 3);

void require(bool ok, const char *why) {
  if (!ok) throw std::runtime_error(why);
}

template <typename F>
void rejects(F operation, std::string_view reason) {
  try {
    operation();
  } catch (const std::runtime_error &e) {
    if (std::string_view(e.what()).find(reason) != std::string_view::npos) return;
    throw;
  }
  throw std::runtime_error("expected rejection: " + std::string(reason));
}

void roundTrip() {
  MosaixZmqReceiver receiver(endpoint);
  MosaixTimeframe first{0, {}};
  for (std::uint8_t layer = 0; layer < 6; ++layer)
    first.hits.push_back({layer, 11, 155, 443, 10u + layer});
  first.hits.push_back({0, 0, 0, 0, 1});
  first.hits.push_back({0, 0, 0, 0, 1});
  const std::vector<MosaixTimeframe> frames{
      first, {1, {}}, {2, {{3, 2, 1, 4, 0xffffffffu}}}};
  auto sent = std::async(std::launch::async, [&, address = receiver.boundEndpoint()] {
    MosaixZmqSender sender(address, stream);
    rejects([&] { sender.send(frames[1]); }, "timeframe_id");
    for (const auto &tf : frames) sender.send(tf);
    sender.endStream();
  });
  for (const auto &tf : frames) {
    const auto msg = receiver.receiveNext();
    require(msg.wire.kind == StreamMessageKind::data &&
                msg.wire.encoding == PayloadEncoding::mosaixTimeframeFlatBuffer &&
                msg.wire.streamId == stream && msg.wire.sequence == tf.timeframeId &&
                msg.timeframe == tf, "MXTF DATA mismatch");
    require(msg.wire.payload == serializeMosaixCommonTimeframe(tf), "bytes changed");
  }
  const auto eos = receiver.receiveNext();
  require(eos.wire.kind == StreamMessageKind::endOfStream &&
              eos.wire.streamId == stream && eos.wire.sequence == frames.size() &&
              eos.wire.encoding == PayloadEncoding::none &&
              eos.wire.payload.empty() && !eos.timeframe, "invalid EOS");
  sent.get(); // All DATA and EOS ACKs verified by the REQ sender.
}

// Independent wire fixture for sequences and encodings the sender cannot emit.
using Header = std::array<std::uint8_t, 32>;
Header header(std::uint8_t kind, std::uint8_t encoding, std::uint64_t sequence,
              std::uint64_t size) {
  Header bytes{'E', 'T', 'Z', '1', 0, 3, kind, encoding};
  for (int i = 0; i < 8; ++i) {
    bytes[15 - i] = stream >> (8 * i);
    bytes[23 - i] = sequence >> (8 * i);
    bytes[31 - i] = size >> (8 * i);
  }
  return bytes;
}

struct Peer {
  MosaixZmqReceiver receiver{endpoint};
  zmq::context_t context{1};
  zmq::socket_t req{context, zmq::socket_type::req};

  Peer() {
    req.set(zmq::sockopt::linger, 0);
    req.set(zmq::sockopt::sndtimeo, 3000);
    req.set(zmq::sockopt::rcvtimeo, 3000);
    req.connect(receiver.boundEndpoint());
  }

  void send(const Header &h, const Bytes &payload) {
    require(req.send(zmq::buffer(h), zmq::send_flags::sndmore).has_value() &&
                req.send(zmq::buffer(payload), zmq::send_flags::none).has_value(),
            "request send failed");
  }

  void ack(std::uint64_t sequence) {
    zmq::message_t h, payload;
    const auto expected = header(3, 0, sequence, 0);
    require(req.recv(h).has_value() && h.size() == expected.size() &&
                std::memcmp(h.data(), expected.data(), h.size()) == 0 &&
                req.get(zmq::sockopt::rcvmore) && req.recv(payload).has_value() &&
                payload.size() == 0 && !req.get(zmq::sockopt::rcvmore), "bad ACK");
  }

  void reject(const Bytes &data, std::uint8_t encoding, std::uint64_t sequence,
              std::string_view reason) {
    send(header(1, encoding, sequence, data.size()), data);
    rejects([&] { receiver.receiveNext(); }, reason);
    req.set(zmq::sockopt::rcvtimeo, 100);
    zmq::message_t reply;
    require(!req.recv(reply), "invalid DATA was acknowledged");
  }
};

void queueBoundary() {
  const auto data = serializeMosaixCommonTimeframe({0, {}});
  for (int fault = 0; fault < 5; ++fault) {
    Peer peer;
    peer.send(header(1, 3, 0, data.size()), data);
    auto pending = peer.receiver.receivePending();
    peer.req.set(zmq::sockopt::rcvtimeo, 80);
    zmq::message_t reply;
    std::vector<MosaixTimeframe> queue;
    std::vector<std::string> stages;
    auto commit = [&] {
      return commitMosaixData([&] {
        require(!peer.req.recv(reply), "ACK while waiting for queue capacity");
        if (fault == 1) return false;
        if (fault == 2) throw std::runtime_error("queue failure");
        queue.push_back(std::move(*pending.timeframe));
        return true;
      }, [&] {
        require(queue.size() == 1, "no ownership at ACK");
        if (fault == 3) throw std::runtime_error("send failure");
        peer.receiver.acknowledgeLast();
      }, [&](const char* stage) {
        stages.emplace_back(stage);
        if (fault == 4 && stages.back() == "ack") throw std::runtime_error("journal failure");
      });
    };
    if (fault == 4) rejects(commit, "journal failure");
    else if (fault >= 2) rejects(commit, fault == 2 ? "queue failure" : "send failure");
    else require(commit() == (fault == 0), "wrong admission result");
    if (!fault || fault == 4) peer.ack(0);
    else require(!peer.req.recv(reply), "unexpected wire ACK");
    if (!fault || fault >= 3) {
      require(queue.size() == 1 && queue.front().timeframeId == 0, "lost registered TF");
      require(stages == std::vector<std::string>{"queued", "accepted", fault == 3 ? "ack_failed" : "ack"},
              "bad audit order");
    } else require(queue.empty() && stages.empty(), "accepted without registration");
  }
}

void wireTests() {
  const auto data = serializeMosaixCommonTimeframe({0, {}});
  Peer{}.reject(data, 255, 0, "payload encoding");
  for (auto encoding : {1, 2})
    Peer{}.reject(data, encoding, 0, "expected MXTF");
  Peer{}.reject(serializeMosaixCommonTimeframe({1, {}}), 3, 0, "timeframe_id");
  auto truncated = data;
  truncated.resize(8);
  Peer{}.reject(truncated, 3, 0, "invalid MOSAIX FlatBuffer");

  flatbuffers::FlatBufferBuilder builder;
  const std::vector<mosaix_fb::Hit> hits{{6, 0, 0, 0, 0}};
  const auto entries = builder.CreateVectorOfStructs(hits);
  mosaix_fb::FinishTimeframeBuffer(builder, mosaix_fb::CreateTimeframe(builder, 0, entries));
  Peer{}.reject(Bytes(builder.GetBufferPointer(), builder.GetBufferPointer() +
                      builder.GetSize()), 3, 0, "coordinate out of range");

  enum class Case { gap, conflict, retry };
  for (auto scenario : {Case::gap, Case::conflict, Case::retry}) {
    Peer peer;
    const auto h = header(1, 3, 0, data.size());
    peer.send(h, data);
    require(peer.receiver.receiveNext().wire.payload == data, "first DATA missing");
    peer.ack(0);
    if (scenario == Case::gap) {
      peer.reject(serializeMosaixCommonTimeframe({2, {}}), 3, 2, "stream sequence");
    } else if (scenario == Case::conflict) {
      peer.reject(serializeMosaixCommonTimeframe({0, {{1, 2, 3, 4, 5}}}), 3, 0,
                  "内容の異なる再送");
    } else {
      int repeats = 0;
      peer.receiver.onRepeatedAck([&](auto id, auto seq) {
        require(id == stream && seq == 0, "wrong repeat identity");
        ++repeats;
      });
      peer.send(h, data);
      auto next = std::async(std::launch::async, [&] { return peer.receiver.receiveNext(); });
      peer.ack(0);
      peer.send(header(2, 0, 1, 0), {});
      require(next.get().wire.kind == StreamMessageKind::endOfStream,
              "duplicate delivered twice");
      peer.ack(1);
      require(repeats == 1, "missing repeat ACK audit");
    }
  }
}
} // namespace

int main(int argc, char**) {
  try {
    if (argc > 1) {
      queueBoundary();
      return 0;
    }
    roundTrip();
    wireTests();
  } catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
  }
  return 0;
}
