// Private stdin protocol from direct_mxcr_zmq. Only MXTF bytes go on the wire.
#include "MosaixZmqTransport.h"

#include <nlohmann/json.hpp>

#include <chrono>
#include <fstream>
#include <iostream>
#include <limits>

namespace {
using namespace eic::telescope::streaming;

template <typename T>
T number(const nlohmann::json &value) {
  if (!value.is_number_unsigned() ||
      value.get<std::uint64_t>() > std::numeric_limits<T>::max())
    throw std::runtime_error("invalid unsigned MXTF field");
  return value.get<T>();
}

MosaixTimeframe parse(const nlohmann::json &doc) {
  MosaixTimeframe tf{number<std::uint64_t>(doc.at("timeframe_id")), {}};
  if (doc.contains("active_layer_mask"))
    tf.activeLayerMask = number<std::uint8_t>(doc.at("active_layer_mask"));
  const auto &hits = doc.at("hits");
  if (!hits.is_array()) throw std::runtime_error("expected MXTF hit array");
  tf.hits.reserve(hits.size());
  for (const auto &hit : hits) {
    if (!hit.is_array() || hit.size() != 5)
      throw std::runtime_error("expected layer, tile, column, row, window");
    tf.hits.push_back({number<std::uint8_t>(hit[0]), number<std::uint8_t>(hit[1]),
                       number<std::uint16_t>(hit[2]), number<std::uint16_t>(hit[3]),
                       number<std::uint32_t>(hit[4])});
  }
  return tf;
}
} // namespace

int main(int argc, char **argv) {
  try {
    if (argc != 3 && argc != 4)
      throw std::runtime_error("usage: MosaixMxtfSender ENDPOINT STREAM_ID [ACK_LOG]");
    std::ofstream audit;
    if (argc == 4) {
      audit.exceptions(std::ios::failbit | std::ios::badbit);
      audit.open(argv[3]);
    }
    eic::telescope::streaming::transport::MosaixZmqSender sender(argv[1], std::stoull(argv[2]));
    std::ios::sync_with_stdio(false);
    std::string line;
    std::uint64_t count = 0;
    while (std::getline(std::cin, line)) {
      if (line == "EOS " + std::to_string(count)) {
        sender.endStream();
        if (audit.is_open()) audit.close();
        return 0;
      }
      sender.send(parse(nlohmann::json::parse(line)));
      if (audit.is_open()) {
        const auto now = std::chrono::steady_clock::now().time_since_epoch();
        audit << count << ' ' << std::chrono::duration_cast<std::chrono::nanoseconds>(now).count() << '\n';
      }
      ++count;
    }
    throw std::runtime_error("missing builder EOS");
  } catch (const std::exception &e) {
    std::cerr << "MXTF sender: " << e.what() << '\n';
    return 1;
  }
}
