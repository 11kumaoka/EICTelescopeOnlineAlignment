#pragma once

#include "MosaixCellID.h"
#include <filesystem>
#include <fstream>
#include <iostream>
#include <random>
#include <unordered_set>
#include <nlohmann/json.hpp>

namespace mosaix::monitoring {

// One writer per snapshot directory. A new session never inherits a previous
// process's commands, even if run_id and the output directory are reused.
class MonitoringMask {
  using Json = nlohmann::json;
  std::string session = std::to_string(std::mt19937_64(std::random_device{}())());
  std::uint64_t revision = 0, since = 0;
  std::unordered_set<std::uint64_t> ids;
  Json pixels = Json::array();

public:
  bool contains(std::uint64_t id) const { return ids.contains(id); }
  bool changed() const { return revision != 0; }
  bool empty() const { return ids.empty(); }

  Json status(bool live) const {
    return {{"session", session}, {"revision", revision}, {"since_tf", since},
            {"pixels", pixels}, {"live", live}};
  }

  // Called by the snapshot writer under the same lock as histogram updates.
  bool update(const std::filesystem::path& directory, std::uint64_t frames,
              unsigned layers = mosaix_layers::legacyCount) {
    try {
      const auto path = directory / "monitoring_pixel_mask.json";
      if (!std::filesystem::is_regular_file(std::filesystem::symlink_status(path)) ||
          std::filesystem::file_size(path) > 262144) return false;
      std::ifstream input(path);
      const auto request = Json::parse(input);
      if (request.at("session") != session || request.at("revision") != revision + 1) return false;
      auto next = request.at("pixels");
      if (!next.is_array() || next.size() > 2048) return false;
      std::unordered_set<std::uint64_t> selected;
      for (const auto& p : next) {
        if (!p.is_object() || p.size() != 4) return false;
        for (auto key : {"layer", "tile", "column", "row"})
          if (!p.at(key).is_number_unsigned()) return false;
        if (p.at("layer") >= layers) return false;
        selected.insert(eic::telescope::streaming::mosaixCellID(
            p.at("layer"), p.at("tile"), p.at("column"), p.at("row")));
      }
      if (selected.size() != next.size()) return false;
      ids.swap(selected);
      pixels.swap(next);
      ++revision;
      since = frames;
      return true;
    } catch (const std::exception& e) {
      std::cerr << "Ignoring invalid monitoring mask: " << e.what() << '\n';
      return false;
    }
  }
};

} // namespace mosaix::monitoring
