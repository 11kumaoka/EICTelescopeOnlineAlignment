// Small loopback fixture for validation.check_mxtf_parent.
#include "MosaixZmqTransport.h"
#include <iostream>

int main(int argc, char **argv) {
  using namespace eic::telescope::streaming;
  using namespace eic::telescope::streaming::transport;
  try {
    if (argc == 3 && std::string_view(argv[2]) == "--invalid") {
      TransportOptions options;
      options.deliveryMode = DeliveryMode::acknowledgedRequestReply;
      options.timeout = std::chrono::milliseconds(1500);
      options.acknowledgementRetries = 0;
      TimeframeSender sender(argv[1], options);
      sender.beginStream(73);
      auto bytes = serializeMosaixCommonTimeframe({0, {}});
      bytes.resize(8);
      try {
        sender.sendPayload(bytes, PayloadEncoding::mosaixTimeframeFlatBuffer);
      } catch (const TransportTimeout &) {
        return 0;
      }
      throw std::runtime_error("invalid MXTF acknowledged");
    }
    const bool stepped = argc == 3 && std::string_view(argv[2]) == "--stepped";
    const bool benchmark = argc == 4 && std::string_view(argv[2]) == "--benchmark";
    const bool tracking = stepped || benchmark || (argc == 3 && std::string_view(argv[2]) == "--tracking");
    auto pause = [stepped] {
      if (stepped && std::cin.get() != '\n') throw std::runtime_error("Missing validation step");
    };
    if (argc != 2 && !tracking) throw std::runtime_error("expected ENDPOINT [--invalid|--tracking|--stepped|--benchmark N]");
    MosaixZmqSender sender(argv[1], 73);
    MosaixTimeframe tf{0, {}};
    for (std::uint8_t layer = 0; layer < 6; ++layer)
      tf.hits.push_back({layer, layer, 155, 443, layer});
    tf.hits.push_back(tf.hits.back());
    sender.send(tf);
    pause();
    sender.send({1, {}});
    sender.send({2, {{4, 0, 12, 34, 3}, {4, 0, 12, 34, 4}}});
    pause();
    sender.send({3, {{0, 11, 0, 0, 100}}});
    if (tracking) {
      MosaixTimeframe straight{4, {}};
      for (std::uint8_t layer = 0; layer < 6; ++layer)
        straight.hits.push_back({layer, 0, 120, 30, 1});
      const auto count = benchmark ? std::stoul(argv[3]) : 1UL;
      for (unsigned long i = 0; i < count; ++i) {
        straight.timeframeId = 4 + i;
        sender.send(straight);
      }
      pause();
    }
    sender.endStream();
  } catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
  }
}
