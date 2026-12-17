// Exercise a second writer revision with an unchanged Timeslice count.
#include "../monitoring/SnapshotWriter.h"

#include <TROOT.h>
#include <TUUID.h>
#include <TH1D.h>
#include <filesystem>
#include <fstream>
#include <iostream>

int main() {
  using namespace mosaix::monitoring;
  namespace fs = std::filesystem;
  ROOT::EnableThreadSafety();
  const auto path = fs::temp_directory_path() / TUUID().AsString();
  try {
    SnapshotConfig config;
    config.directory = path.string();
    config.intervalSeconds = .02;
    auto writer = startWriter(config, 0, [](std::uint64_t previous) {
      Snapshot copy;
      if (previous >= 2) return copy;
      copy.revision = previous + 1;
      copy.timeframes = 1;
      copy.activeLayerMask = 63;
      copy.captured = std::chrono::system_clock::now();
      copy.runs[42] = 1;
      auto& runs = copy.tracks.emplace();
      auto& stats = runs["42"]["0"];
      ++stats.events;
      stats.addFit(6, 3);
      if (previous == 1) {
        ++stats.events;
        stats.addFit(1, 0);
        stats.addFit(2, -1);
      }
      TDirectory::TContext context(nullptr);
      auto hist = std::make_unique<TH1D>("tracks_per_event", "", 3, -.5, 2.5);
      hist->Fill(1);
      if (previous) hist->Fill(2);
      copy.histograms.push_back(std::move(hist));
      return copy;
    });
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(10);
    const auto index = path / "latest.json";
    while (std::chrono::steady_clock::now() < deadline) {
      if (fs::exists(index) && nlohmann::json::parse(std::ifstream(index)).at("snapshot_id") == 2) break;
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    writer.request_stop();
    writer.join();
    const auto meta = nlohmann::json::parse(std::ifstream(index));
    const auto& stats = meta.at("track_summary").at("42").at("0");
    if (meta.at("snapshot_id") != 2 || meta.at("timeframes") != 1 ||
        meta.at("entries").at("tracks_per_event") != 2 || stats.at("invalid_ndf") != 2 ||
        stats.at("tracks") != 3 || stats.at("chi2_ndf").at("count") != 1 ||
        stats.at("chi2_ndf").at("sum") != 2 || stats.at("chi2_ndf").at("sum_squares") != 4)
      throw std::runtime_error("Unexpected track-only update or NDF handling");
    fs::remove_all(path);
  } catch (const std::exception& e) {
    std::cerr << path << ": " << e.what() << '\n';
    return 1;
  }
}
