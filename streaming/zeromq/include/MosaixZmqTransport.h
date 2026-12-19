#pragma once

#include "MosaixTimeframeSerialization.h"
#include "TelescopeZmqTransport.h"

#include <optional>

namespace eic::telescope::streaming::transport {

// Internal MXTF validation stream. Both endpoints use ETZ1 v3.
class MosaixZmqSender {
public:
  MosaixZmqSender(std::string_view endpoint, std::uint64_t streamId,
                  TransportOptions options = {});
  void send(const MosaixTimeframe &timeframe);
  void endStream() { sender.endStream(); }

private:
  TimeframeSender sender;
  std::uint64_t nextId{};
};

struct ReceivedMosaixMessage {
  ReceivedStreamMessage wire;
  // Absent only for EOS. A DATA message may have zero hits.
  std::optional<MosaixTimeframe> timeframe;
};

class MosaixZmqReceiver {
public:
  explicit MosaixZmqReceiver(std::string_view endpoint,
                             TransportOptions options = {});
  const std::string &boundEndpoint() const { return receiver.boundEndpoint(); }

  // ACK confirms validated reception only, never EICrecon reconstruction.
  // A validation failure leaves the request unacknowledged and ends the stream.
  ReceivedMosaixMessage receiveNext();
  // A queued consumer must take ownership before replying to a DATA request.
  ReceivedMosaixMessage receivePending();
  void acknowledgeLast() { receiver.acknowledgeLast(); }
  void onRepeatedAck(TimeframeReceiver::RepeatObserver observer) {
    receiver.onRepeatedAck(std::move(observer));
  }

private:
  TimeframeReceiver receiver;
};

} // namespace eic::telescope::streaming::transport
