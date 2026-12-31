#include "SnapshotWriter.h"

#include <TFile.h>
#include <TGraph.h>
#include <TObjString.h>
#include <TUUID.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <charconv>
#include <cmath>
#include <condition_variable>
#include <deque>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <mutex>
#include <string_view>
#include <syncstream>
#include <sstream>
#include <stdexcept>

namespace mosaix::monitoring {

// Build ROOT objects outside the event lock. Sparse IDs are graph coordinates,
// never empty bins. Reset the rolling sum at every run boundary.
void TimeframeTracks::write(Cache& cache) const {
  if (peak >= std::numeric_limits<int>::max() - 2)
    throw std::overflow_error("Too many tracks per MOSAIX timeframe");
  TH1D multiplicity("track_multiplicity", "Track Multiplicity;Tracks per parent timeframe;Timeframes",
                    static_cast<int>(peak + 1), -0.5, peak + 0.5);
  multiplicity.SetDirectory(nullptr);
  for (const auto& [run, blocks] : runs) {
    auto& series = cache[run];
    series.update(*this, run);
    if (series.ids.size() > std::numeric_limits<int>::max())
      throw std::overflow_error("Too many MOSAIX timeframes for TGraph");
    // Keep full-resolution, independent ROOT objects in every publication.
    // Fill once per TF to preserve TH1 entries and statistics exactly.
    for (const double n : series.counts) multiplicity.Fill(n);
    const auto suffix = runs.size() == 1 ? std::string{} : "_run" + std::to_string(run);
    const auto size = static_cast<int>(series.ids.size());
    TGraph tracks(size, series.ids.data(), series.counts.data());
    TGraph mean(size, series.ids.data(), series.means.data());
    tracks.SetName(("tracks_per_timeframe" + suffix).c_str());
    mean.SetName(("mean_tracks_per_timeframe" + suffix).c_str());
    // ROOT creates the axis histogram when parsing titles with semicolons.
    tracks.SetTitle("Tracks per Timeframe;Parent Timeframe ID;Tracks");
    mean.SetTitle(("Mean Tracks per Timeframe;Parent Timeframe ID;Mean tracks (" +
                   std::to_string(window) + " TF)").c_str());
    if (tracks.Write() <= 0 || mean.Write() <= 0)
      throw std::runtime_error("Cannot write MOSAIX timeframe graphs");
  }
  if (multiplicity.Write() <= 0)
    throw std::runtime_error("Cannot write MOSAIX track multiplicity");
}

namespace {
namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;
using Seconds = std::chrono::duration<double>;
using Json = nlohmann::json;

struct TemporaryFiles {
  fs::path root, index, bins;
  ~TemporaryFiles() {
    std::error_code ignored;
    fs::remove(root, ignored);
    fs::remove(index, ignored);
    fs::remove(bins, ignored);
  }
};

void writeRoot(const fs::path& path, const Snapshot& data, const std::string& metadata,
               TimeframeTracks::Cache& cache) {
  TDirectory::TContext context(nullptr);
  TFile file(path.c_str(), "CREATE");
  if (file.IsZombie()) throw std::runtime_error("cannot create " + path.string());
  for (const auto& h : data.histograms) {
    if (h->Write() <= 0) throw std::runtime_error("cannot write " + std::string(h->GetName()));
  }
  if (data.tracks) data.timeframeTracks.write(cache);
  if (TObjString(metadata.c_str()).Write("snapshot_metadata") <= 0)
    throw std::runtime_error("cannot write snapshot metadata");
  file.Close();
  if (file.TestBit(TFile::kWriteError) || file.IsOpen())
    throw std::runtime_error("failed closing " + path.string());
}

// Every intermediate frame contains absolute values only for bins changed
// since the preceding publication. The browser can request any subset by name.
void writePatches(const fs::path& path, const Snapshot& data, const Json& metadata) {
  Json header{{"snapshot_id", metadata.at("snapshot_id")}, {"run_id", metadata.at("run_id")},
              {"map_base", metadata.at("map_base")}};
  std::uint64_t offset = 0;
  for (const auto& patch : data.patches) {
    header["maps"][patch.name] = {offset, patch.words.size()/3, patch.entries, patch.stats};
    offset += patch.words.size() * sizeof(std::uint32_t);
  }
  std::ofstream out;
  out.exceptions(std::ios::failbit | std::ios::badbit);
  out.open(path, std::ios::binary);
  out << header.dump() << '\n';
  for (const auto& patch : data.patches) {
    if (!patch.words.empty())
      out.write(reinterpret_cast<const char*>(patch.words.data()),
                static_cast<std::streamsize>(patch.words.size() * sizeof(std::uint32_t)));
  }
  out.close();
}

void publish(const fs::path& directory, const fs::path& target, const Snapshot& data,
             const SnapshotConfig& cfg, unsigned reference, std::uint64_t id,
             std::uint64_t base, TimeframeTracks::Cache& cache) {
  const auto millis = std::chrono::duration_cast<std::chrono::milliseconds>(
      data.captured.time_since_epoch()).count();
  Json metadata{{"snapshot_id", id}, {"file", target.filename().string()},
                {"captured_unix_ms", millis}, {"run_id", cfg.runId},
                {"timeframes", data.timeframes}, {"reference_layer", reference},
                {"active_layer_mask", data.activeLayerMask}, {"alignment_versions", data.versions}};
  if (cfg.layerCount != mosaix_layers::legacyCount) metadata["layer_count"] = cfg.layerCount;
  if (!data.monitoringMask.is_null()) metadata["monitoring_mask"] = data.monitoringMask;
  if (!data.hotChannels.is_null()) metadata["hot_channels"] = data.hotChannels;
  if (data.tracks) {
    metadata["track_summary"] = *data.tracks;
    metadata["mean_tracks_window"] = data.timeframeTracks.window;
    metadata["entries"]["track_multiplicity"] = data.timeframes;
  }
  metadata["run_numbers"] = Json::object();
  for (const auto& [run, count] : data.runs)
    metadata["run_numbers"][std::to_string(run)] = count;
  if (cfg.runId.empty() && data.runs.size() == 1)
    metadata["run_id"] = std::to_string(data.runs.begin()->first);
  for (const auto& h : data.histograms)
    metadata["entries"][h->GetName()] = h->GetEntries();

  const bool live = !data.patches.empty();
  if (live) {
    if (!base || id <= base || id - base >= 32) throw std::runtime_error("Broken map chain");
    metadata["map_base"] = base;
    for (const auto& patch : data.patches) metadata["entries"][patch.name] = patch.entries;
  }
  fs::create_directories(directory);
  const std::string prefix = std::string(".snapshot-") + TUUID().AsString();
  TemporaryFiles temp{directory / (prefix + ".tmp"), directory / (prefix + ".json.tmp"),
                      directory / (prefix + ".bins.tmp")};
  const auto encoded = metadata.dump();
  writeRoot(temp.root, data, encoded, cache);
  if (live) writePatches(temp.bins, data, metadata);
  std::ofstream index;
  index.exceptions(std::ios::failbit | std::ios::badbit);
  index.open(temp.index);
  index << encoded << '\n';
  index.close();

  // Same-directory link is atomic and, unlike rename, never replaces a snapshot.
  auto bins = target;
  bins.replace_extension(".bins");
  bool linked = false;
  fs::create_hard_link(temp.root, target);
  try {
    if (live) {
      fs::create_hard_link(temp.bins, bins);
      linked = true;
    }
    // latest.json remains a standard, complete, independently readable ROOT.
    fs::rename(temp.index, directory / (live ? "live.json" : "latest.json"));
    if (!live) {
      std::error_code ignored;
      fs::remove(directory / "live.json", ignored);
    }
  } catch (...) {
    std::error_code ignored;
    if (linked) fs::remove(bins, ignored);
    fs::remove(target, ignored);
    throw;
  }
}

// Retention can leave gaps. Never reuse an old ID below the last surviving one.
std::uint64_t highestId(const fs::path& directory) {
  fs::create_directories(directory);
  std::uint64_t highest = 0;
  for (const auto& entry : fs::directory_iterator(directory)) {
    const auto filename = entry.path().filename().string();
    std::string_view digits(filename);
    if (digits.starts_with("snapshot_") && digits.ends_with(".root")) digits.remove_prefix(9);
    else if (digits.starts_with("live_") && (digits.ends_with(".root") || digits.ends_with(".bins")))
      digits.remove_prefix(5);
    else continue;
    digits.remove_suffix(5);
    std::uint64_t value;
    const auto end = digits.data() + digits.size();
    const auto result = std::from_chars(digits.data(), end, value);
    if (result.ec == std::errc{} && result.ptr == end) highest = std::max(highest, value);
  }
  return highest;
}

void run(std::stop_token stop, SnapshotConfig cfg, unsigned reference, Capture capture) {
  const fs::path directory(cfg.directory);
  std::condition_variable_any timer;
  std::mutex waitMutex;
  std::unique_lock waitLock(waitMutex);
  std::uint64_t lastRevision = 0;
  std::uint64_t id = 0;
  std::uint64_t base = 0;
  std::vector<fs::path> current;
  TimeframeTracks::Cache cache;
  std::deque<std::pair<Clock::time_point, fs::path>> retired;
  for (;;) {
    timer.wait_for(waitLock, stop, Seconds(cfg.intervalSeconds), [] { return false; });
    const bool final = stop.stop_requested();
    try {
      auto data = capture(lastRevision);
      if (!data.histograms.empty()) {
        if (!id) id = highestId(directory);
        if (id == std::numeric_limits<std::uint64_t>::max())
          throw std::overflow_error("snapshot ID exhausted");
        std::ostringstream name;
        const bool full = data.patches.empty();
        name << (full ? "snapshot_" : "live_") << std::setfill('0') << std::setw(6) << ++id << ".root";
        auto target = directory / name.str();
        const auto start = Clock::now();
        publish(directory, target, data, cfg, reference, id, base, cache);
        lastRevision = data.revision;
        if (cfg.timing) {
          using Millis = std::chrono::duration<double, std::milli>;
          std::osyncstream(std::clog) << "MosaixSnapshotTiming id=" << id << " tf=" << data.timeframes
              << " lock_wait_ms=" << Millis(data.lockWait).count()
              << " lock_held_ms=" << Millis(data.lockHeld).count()
              << " publish_ms=" << Millis(Clock::now() - start).count() << std::endl;
        }
        // Retire a whole chain together. Its first file must outlive its last patch.
        if (full) {
          base = id;
          for (const auto& path : current) retired.emplace_back(Clock::now(), path);
          current.clear();
        } else {
          auto bins = target;
          current.push_back(bins.replace_extension(".bins"));
        }
        current.push_back(std::move(target));
      }
      // Only files superseded by this writer are eligible. Start the reader
      // grace period when latest.json changes, even after a long idle run.
      while (!retired.empty() && Clock::now() - retired.front().first >= Seconds(cfg.retentionSeconds)) {
        std::error_code error;
        fs::remove(retired.front().second, error);
        if (error) std::cerr << "MosaixMonitoring snapshot cleanup: " << error.message() << '\n';
        retired.pop_front();
      }
    } catch (const std::exception& error) {
      std::cerr << "MosaixMonitoring snapshot failed in " << directory << ": " << error.what() << '\n';
    }
    if (final) return;
  }
}
} // namespace

std::jthread startWriter(SnapshotConfig config, unsigned reference, Capture capture) {
  if (config.fullEvery < 1 || config.fullEvery > 32 || !std::isfinite(config.intervalSeconds) || config.intervalSeconds < 0.001 ||
      config.intervalSeconds > 86400 || !std::isfinite(config.retentionSeconds) ||
      config.retentionSeconds <= 0 || config.directory.empty())
    throw std::invalid_argument("Invalid MosaixMonitoring snapshot interval, retention or directory");
  return std::jthread(run, std::move(config), reference, std::move(capture));
}

} // namespace mosaix::monitoring
