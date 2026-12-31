#pragma once

#include "RunStatistics.h"
#include "TrackMonitoring.h"
#include <TUUID.h>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <iostream>

namespace mosaix::monitoring {

inline std::jthread startStatistics(JApplication* app, const SnapshotConfig& cfg,
                                    std::shared_ptr<MonitoringState> data,
                                    std::shared_ptr<RunStatistics> stats) {
  using Json = nlohmann::json;
  using Clock = RunStatistics::Clock;
  auto* params = app->GetJParameterManager();
  const bool mille = params->Exists("MosaixMille:versioned");
  const int size = mille && params->GetParameterValue<bool>("MosaixMille:versioned")
      ? params->GetParameterValue<int>("MosaixMille:acceptedTracksPerBatch") : 0;
  const bool splitting = params->Exists("MosaixSplitting:reconstructOnly") &&
                         !params->GetParameterValue<bool>("MosaixSplitting:reconstructOnly");
  const auto file = std::filesystem::path(cfg.directory) /
      ("statistics-" + std::string(TUUID().AsString()) + ".jsonl");
  return std::jthread([=](std::stop_token stop) {
    try {
      std::filesystem::create_directories(file.parent_path());
      std::ofstream out;
      out.exceptions(std::ios::badbit | std::ios::failbit);
      out.open(file);
      std::condition_variable_any cv;
      std::mutex wait;
      std::unique_lock lock(wait);
      do {
        cv.wait_for(lock, stop, std::chrono::seconds(1), [] { return false; });
        const bool final = stop.stop_requested();
        std::unique_lock guard(stats->mutex);
        const auto now = Clock::now();
        auto runs = stats->runs;
        guard.unlock();
        for (auto& [number, r] : runs) {
          if (!r.received) continue;
          Json tracks = nullptr;
          if (mille) tracks = r.tracks;
          else {
            std::lock_guard state(data->mutex);
            if (auto& summary = data->totals.tracks; summary) {
              auto it = summary->find(std::to_string(number));
              if (it != summary->end())
                for (const auto& [version, group] : it->second) r.tracks += group.tracks;
              tracks = r.tracks;
            }
          }
          Json layers = Json::array();
          for (unsigned i = 0; i < cfg.layerCount; ++i)
            layers.push_back(r.windows && (r.mask & (1u << i)) ? Json(r.layers[i]) : Json(nullptr));
          Json row = {{"run_id", cfg.runId}, {"run_number", number}, {"final", final},
            {"elapsed", std::chrono::duration<double>(now - r.start).count()},
            {"received", r.received}, {"processed", r.processed},
            {"beam", r.windows ? Json(r.beam) : Json(nullptr)},
            {"coincident", r.windows ? Json(r.coincident) : Json(nullptr)}, {"layers", layers},
            {"candidates", splitting ? Json(r.candidates) : Json(nullptr)}, {"tracks", tracks},
            {"alignment", mille ? Json(r.records) : Json(nullptr)},
            {"remaining", size ? Json(size - r.committed[r.version] % size) : Json(nullptr)},
            {"updates", r.updates}, {"rollbacks", r.rollbacks}, {"version", r.version}};
          out << row.dump() << std::endl;
        }
        if (final) break;
      } while (true);
    } catch (const std::exception& error) {
      std::cerr << "MosaixMonitoring statistics failed in " << file << ": " << error.what() << '\n';
    }
  });
}

} // namespace mosaix::monitoring
