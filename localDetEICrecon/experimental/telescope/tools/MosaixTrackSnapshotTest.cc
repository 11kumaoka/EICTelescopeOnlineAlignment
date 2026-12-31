// Exercise a second writer revision with an unchanged Timeslice count.
#include "../monitoring/SnapshotWriter.h"

#include <TROOT.h>
#include <TFile.h>
#include <TGraph.h>
#include <TUUID.h>
#include <TH1D.h>
#include <TH2D.h>
#include <atomic>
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
      copy.timeframes = 4;
      copy.activeLayerMask = 63;
      copy.captured = std::chrono::system_clock::now();
      copy.runs[42] = 3;
      copy.runs[43] = 1;
      copy.timeframeTracks.window = 2;
      copy.timeframeTracks.add(42, 900000, 0);
      copy.timeframeTracks.add(42, 12, 1);
      copy.timeframeTracks.add(42, 10, 2);
      copy.timeframeTracks.add(43, 10, 0);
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
    if (meta.contains("layer_count") || stats.at("residual_x_um").size() != 6 ||
        meta.at("snapshot_id") != 2 || meta.at("timeframes") != 4 ||
        meta.at("entries").at("tracks_per_event") != 2 || stats.at("invalid_ndf") != 2 ||
        stats.at("tracks") != 3 || stats.at("chi2_ndf").at("count") != 1 ||
        stats.at("chi2_ndf").at("sum") != 2 || stats.at("chi2_ndf").at("sum_squares") != 4)
      throw std::runtime_error("Unexpected track-only update or NDF handling");
    TFile file((path / meta.at("file").get<std::string>()).c_str());
    auto* mean = file.Get<TGraph>("mean_tracks_per_timeframe_run42");
    auto* next = file.Get<TGraph>("mean_tracks_per_timeframe_run43");
    auto* hist = file.Get<TH1D>("track_multiplicity");
    if (!mean || !next || !hist || mean->GetN() != 3 || mean->GetPointX(2) != 900000 ||
        mean->GetPointY(0) != 2 || mean->GetPointY(1) != 1.5 || mean->GetPointY(2) != .5 ||
        next->GetN() != 1 || next->GetPointY(0) != 0 || hist->GetBinContent(1) != 2)
      throw std::runtime_error("Incorrect sparse timeframe or run boundary");
    file.Close();

    // A live update must leave the last standalone ROOT readable. Stopping
    // the writer must supersede it with a full map, even at unchanged TF count.
    config.layerCount = 7;
    config.fullEvery = 10;
    std::atomic<bool> finish{false};
    auto stream = startWriter(config, 0, [&](std::uint64_t previous) {
      Snapshot copy;
      if (previous == 3 || (previous == 2 && !finish.load())) return copy;
      copy.revision = previous + 1;
      copy.timeframes = previous ? 2 : 1;
      copy.activeLayerMask = 127;
      copy.runs[42] = copy.timeframes;
      TDirectory::TContext context(nullptr);
      copy.histograms.push_back(std::make_unique<TH1D>("counter", "", 2, 0, 2));
      auto map = std::make_unique<TH2D>("hit_xy_l0", "", 2, 0, 2, 2, 0, 2);
      map->Fill(.5, .5);
      if (previous) map->Fill(.5, .5);
      if (previous == 1) {
        MapChanges changes;
        changes.mark(map->GetNcells(), map->FindFixBin(.5, .5));
        copy.patches.push_back(changes.take(*map));
      } else {
        copy.histograms.push_back(std::move(map));
      }
      return copy;
    });
    const auto live = path / "live.json";
    const auto timeout = std::chrono::steady_clock::now() + std::chrono::seconds(10);
    while (!fs::exists(live) && std::chrono::steady_clock::now() < timeout)
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    const auto tick = nlohmann::json::parse(std::ifstream(live));
    if (tick.at("layer_count") != 7 || tick.at("active_layer_mask") != 127 ||
        tick.at("snapshot_id") != 4 || tick.at("map_base") != 3 ||
        tick.at("entries").at("hit_xy_l0") != 2 ||
        nlohmann::json::parse(std::ifstream(index)).at("snapshot_id") != 3)
      throw std::runtime_error("Invalid live checkpoint");
    std::ifstream bins(path / "live_000004.bins", std::ios::binary);
    std::string header;
    std::getline(bins, header);
    std::uint32_t bin;
    double value;
    bins.read(reinterpret_cast<char*>(&bin), sizeof(bin));
    bins.read(reinterpret_cast<char*>(&value), sizeof(value));
    if (!bins || bin != 5 || value != 2 || bins.peek() != EOF ||
        nlohmann::json::parse(header).at("maps").at("hit_xy_l0").at(1) != 1)
      throw std::runtime_error("Invalid sparse map values");
    finish = true;
    stream.request_stop();
    stream.join();
    const auto last = nlohmann::json::parse(std::ifstream(index));
    TFile finalFile((path / last.at("file").get<std::string>()).c_str());
    auto* finalMap = finalFile.Get<TH2D>("hit_xy_l0");
    if (last.at("layer_count") != 7 || last.at("active_layer_mask") != 127 ||
        last.at("snapshot_id") != 5 || fs::exists(live) || last.contains("map_base") ||
        !finalMap || finalMap->GetBinContent(5) != 2)
      throw std::runtime_error("Missing final complete map");
    finalFile.Close();
    fs::remove_all(path);
  } catch (const std::exception& e) {
    std::cerr << path << ": " << e.what() << '\n';
    return 1;
  }
}
