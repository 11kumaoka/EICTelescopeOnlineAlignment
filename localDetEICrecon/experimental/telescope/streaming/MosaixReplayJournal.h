#pragma once

#include "MosaixTimeframeSerialization.h"

#include <array>
#include <cerrno>
#include <cstdio>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <stdexcept>
#include <string>
#include <system_error>

namespace eic::telescope::streaming {

// Owned by one ReceiverWorker. Only admitted, decoded MXTFs reach append().
// Match mosaixReplayer.mxtf.wire_frame byte-for-byte without another JSON tree.
// A flush makes a TF visible to the coordinator; this is not an fsync per TF.
class MosaixReplayJournal {
  using File = std::unique_ptr<std::FILE, decltype(&std::fclose)>;
  using Path = std::filesystem::path;

  Path directory;
  std::uint32_t limit;
  std::uint64_t frames{}, sealedBytes{};
  File data{nullptr, &std::fclose}, index{nullptr, &std::fclose};
  bool finished{};

  [[noreturn]] static void fail(const char* action) {
    throw std::system_error(errno ? errno : EIO, std::generic_category(), action);
  }

  static File create(const Path& path) {
    File file{std::fopen(path.c_str(), "wbx"), &std::fclose};
    if (!file) fail("Cannot create MXTF replay file");
    return file;
  }

  static void close(File& file) {
    if (file && std::fclose(file.release()) != 0) fail("Cannot close MXTF replay file");
  }

  void seal() {
    if (!data) return;
    const auto bytes = std::ftell(data.get());
    if (bytes < 0) fail("Cannot measure MXTF segment");
    close(data);
    // Match wire_segments.py: cumulative exclusive byte ends, little-endian.
    sealedBytes += static_cast<std::uint64_t>(bytes);
    std::array<unsigned char, 8> end{};
    for (unsigned i = 0; i < end.size(); ++i)
      end[i] = static_cast<unsigned char>(sealedBytes >> (8*i));
    if (std::fwrite(end.data(), 1, end.size(), index.get()) != end.size() ||
        std::fflush(index.get()) != 0 || std::ferror(index.get()))
      fail("Cannot seal MXTF segment");
  }

public:
  MosaixReplayJournal(const Path& output, std::uint32_t segmentTFs)
      : directory(output), limit(segmentTFs) {
    if (!std::filesystem::create_directory(output))
      throw std::runtime_error("MXTF replay directory already exists: " + output.string());
    if (!limit) {
      data = create(output/"wire.jsonl");
      return;
    }
    directory /= "wire";
    if (!std::filesystem::create_directory(directory))
      throw std::runtime_error("MXTF wire directory already exists: " + directory.string());
    index = create(directory/"sealed.u64");
    auto manifest = create(directory/"manifest.tmp");
    if (std::fprintf(manifest.get(), "{\"segment_tfs\":%u}\n", unsigned(limit)) < 0)
      fail("Cannot write MXTF replay manifest");
    close(manifest);
    std::filesystem::rename(directory/"manifest.tmp", directory/"manifest.json");
  }

  void append(const MosaixTimeframe& tf) {
    if (finished || tf.timeframeId != frames)
      throw std::runtime_error("Out-of-order or closed MXTF replay journal");
    if (!data) {
      char name[32];
      std::snprintf(name, sizeof(name), "%012ju.jsonl", std::uintmax_t(frames/limit));
      data = create(directory/name);
    }
    auto* out = data.get();
    if (std::fprintf(out, "{\"timeframe_id\":%ju,\"hits\":[", std::uintmax_t(tf.timeframeId)) < 0)
      fail("Cannot write MXTF replay header");
    const char* separator = "";
    for (const auto& hit : tf.hits) {
      if (std::fprintf(out, "%s[%u,%u,%u,%u,%u]", separator, unsigned(hit.layer),
                       unsigned(hit.tile), unsigned(hit.column), unsigned(hit.row),
                       unsigned(hit.window)) < 0)
        fail("Cannot write MXTF replay hits");
      separator = ",";
    }
    if (std::fputc(']', out) == EOF ||
        (tf.activeLayerMask != mosaix_layers::legacyMask &&
         std::fprintf(out, ",\"active_layer_mask\":%u", unsigned(tf.activeLayerMask)) < 0) ||
        std::fputs("}\n", out) == EOF || std::fflush(out) != 0 || std::ferror(out))
      fail("Cannot publish MXTF replay record");
    ++frames;
    if (limit && frames % limit == 0) seal();
  }

  // Called explicitly on EOS or operator stop only. A failed receiver closes
  // its files via RAII without making a partial tail eligible for reclamation.
  void finish() {
    if (finished) return;
    if (limit) seal();
    else close(data);
    close(index);
    finished = true;
  }
};

} // namespace eic::telescope::streaming
