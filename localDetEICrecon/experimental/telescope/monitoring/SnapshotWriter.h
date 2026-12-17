#pragma once

#include "TrackStatistics.h"
#include <TH1.h>
#include <optional>
#include <chrono>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <string>
#include <thread>
#include <vector>

namespace mosaix::monitoring {

struct SnapshotConfig {
  bool enabled = false;
  double intervalSeconds = 2;
  double retentionSeconds = 60;
  std::string directory = "monitoring";
  std::string runId;
};

struct Snapshot {
  std::uint64_t revision = 0;
  std::optional<TrackSummary> tracks;
  std::uint64_t timeframes = 0;
  unsigned activeLayerMask = 0;
  std::chrono::system_clock::time_point captured;
  std::map<std::string, std::uint64_t> versions;
  std::map<int, std::uint64_t> runs;
  std::vector<std::unique_ptr<TH1>> histograms;
};

// An empty histogram vector means no change since the last successful publication.
using Capture = std::function<Snapshot(std::uint64_t)>;
std::jthread startWriter(SnapshotConfig config, unsigned reference, Capture capture);

} // namespace mosaix::monitoring
