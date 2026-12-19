#include "MosaixZmqTransport.h"

namespace eic::telescope::streaming::transport {
namespace {

TransportOptions acknowledged(TransportOptions options, bool defer) {
  options.deliveryMode = DeliveryMode::acknowledgedRequestReply;
  options.deferAcknowledgement = defer;
  return options;
}

void checkId(const MosaixTimeframe &tf, std::uint64_t sequence) {
  if (tf.timeframeId != sequence) {
    throw std::runtime_error("MXTF timeframe_id " + std::to_string(tf.timeframeId) +
                             " differs from sequence " + std::to_string(sequence));
  }
}

} // namespace

MosaixZmqSender::MosaixZmqSender(std::string_view endpoint, std::uint64_t streamId,
                                 TransportOptions options)
    : sender(endpoint, acknowledged(options, false)) {
  sender.beginStream(streamId);
}

void MosaixZmqSender::send(const MosaixTimeframe &timeframe) {
  checkId(timeframe, nextId);
  sender.sendPayload(serializeMosaixCommonTimeframe(timeframe),
                     PayloadEncoding::mosaixTimeframeFlatBuffer);
  ++nextId;
}

MosaixZmqReceiver::MosaixZmqReceiver(std::string_view endpoint,
                                     TransportOptions options)
    : receiver(endpoint, acknowledged(options, true)) {}

ReceivedMosaixMessage MosaixZmqReceiver::receiveNext() {
  auto message = receivePending();
  acknowledgeLast();
  return message;
}

ReceivedMosaixMessage MosaixZmqReceiver::receivePending() {
  ReceivedMosaixMessage result{receiver.receiveNext(), std::nullopt};
  const auto &wire = result.wire;
  if (wire.kind == StreamMessageKind::data) {
    if (wire.encoding != PayloadEncoding::mosaixTimeframeFlatBuffer) {
      throw std::runtime_error("expected MXTF payload encoding");
    }
    result.timeframe = deserializeMosaixCommonTimeframe(wire.payload);
    checkId(*result.timeframe, wire.sequence);
  }
  return result;
}

} // namespace eic::telescope::streaming::transport
