#pragma once

#include <zlib.h>
#include <cstdint>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace eicrecon::telescope {

// Each event is an independent zlib frame. A reader can seek straight to it
// without keeping previous events or a decompressor alive between requests.
class MosaixAttemptLog {
public:
  static constexpr std::size_t maxSize = 64u * 1024u * 1024u;

  struct Frame {
    std::vector<Bytef> bytes;
    std::size_t rawSize;
  };

  // Compression runs on the event worker, outside the shared output lock.
  static Frame compress(const std::string& payload) {
    if (payload.empty() || payload.size() > maxSize)
      throw std::length_error("Invalid MOSAIX attempt record size");
    uLongf size = compressBound(payload.size());
    Frame result{std::vector<Bytef>(size), payload.size()};
    if (compress2(result.bytes.data(), &size, reinterpret_cast<const Bytef*>(payload.data()),
                  payload.size(), Z_BEST_SPEED) != Z_OK)
      throw std::runtime_error("Cannot compress MOSAIX attempt record");
    result.bytes.resize(size);
    return result;
  }

  void open(const std::string& journal) {
    output.exceptions(std::ios::badbit | std::ios::failbit);
    output.open(journal + ".attempts.zlib", std::ios::binary | std::ios::app | std::ios::ate);
    next = static_cast<std::uint64_t>(output.tellp());
  }

  // Caller serializes both files under the same lock. Flush the frame before
  // publishing its index in the newline-delimited tracking journal.
  std::uint64_t append(const Frame& frame) {
    const auto start = next;
    output.write(reinterpret_cast<const char*>(frame.bytes.data()), frame.bytes.size());
    output.flush();
    next += frame.bytes.size();
    return start;
  }

  void close() {
    if (output.is_open()) output.close();
  }

private:
  std::ofstream output;
  std::uint64_t next = 0;
};

} // namespace eicrecon::telescope
