#include "TelescopeTimeframeSerialization.h"
#include "TelescopeZmqTransport.h"
#include <iostream>
#include <stdexcept>
#include <string>

int main(int argc, char** argv) {
  using namespace eic::telescope::streaming;
  try {
    if (argc != 3) throw std::runtime_error("usage: MosaixTimeframeSender ENDPOINT STREAM_ID");
    transport::TransportOptions options;
    options.deliveryMode = transport::DeliveryMode::acknowledgedRequestReply;
    transport::TimeframeSender sender(argv[1], options);
    sender.beginStream(std::stoull(argv[2]));
    std::ios::sync_with_stdio(false);
    std::string line;
    std::uint64_t count = 0;
    while (std::getline(std::cin, line)) {
      if (line == "EOS " + std::to_string(count)) {
        sender.endStream();
        return 0;
      }
      const auto tf = serializeMosaixTimeframe(line);
      if (tf.metadata.sourceEntry != count) throw std::runtime_error("nonconsecutive TF index");
      sender.sendTimeframe(tf.bytes);
      ++count;
    }
    throw std::runtime_error("missing or inconsistent builder EOS");
  } catch (const std::exception& e) {
    std::cerr << "MOSAIX sender: " << e.what() << '\n';
    return 1;
  }
}
