// Standalone regression for the history shared by live and final ROOT snapshots.
#include "../monitoring/TimeframeTracks.h"

#include <iostream>
#include <map>
#include <random>

using mosaix::monitoring::TimeframeTracks;
using Counts = std::map<std::uint64_t, std::uint64_t>;

void check(bool success) {
  if (!success) throw std::runtime_error("MOSAIX timeframe history mismatch");
}

// Independent reference: walk the ordered parents from the start of each run.
void compare(const TimeframeTracks::Series& series, const Counts& counts, int width) {
  check(series.ids.size() == counts.size() && series.counts.size() == counts.size()
        && series.means.size() == counts.size());
  std::size_t i = 0;
  std::uint64_t total = 0;
  auto first = counts.begin();
  for (const auto& [id, n] : counts) {
    total += n;
    if (i >= static_cast<std::size_t>(width)) total -= (first++)->second;
    check(series.ids[i] == static_cast<double>(id) && series.counts[i] == static_cast<double>(n));
    check(series.means[i] == static_cast<double>(total) / std::min<std::size_t>(i + 1, width));
    ++i;
  }
}

int main() {
  TimeframeTracks live;
  TimeframeTracks::Cache cache;
  Counts counts;
  live.window = 1700;
  for (unsigned i = 0; i < 4096; ++i) {
    if (i == 2200) continue;
    live.add(42, i, i % 7);
    counts[i] = i % 7;
  }
  live.add(43, 7, 0);
  auto pinned = live;
  auto before = counts;
  auto& series = cache[42];
  check(series.update(live, 42) == 4095);
  check(series.update(live, 42) == 0);
  live.add(42, 900000, 0);
  counts[900000] = 0;
  check(series.update(live, 42) == 1);
  compare(series, counts, live.window);
  live.add(42, 2200, 9);
  counts[2200] = 9;
  check(series.update(live, 42) == counts.size() - 2048);
  compare(series, counts, live.window);
  cache[43].update(live, 43);
  compare(cache[43], {{7, 0}}, live.window);

  bool duplicate = false;
  try { live.add(42, 2200, 0); }
  catch (const std::runtime_error&) { duplicate = true; }
  check(duplicate);
  // The producer is allowed to advance while the writer reads an older copy.
  series.update(pinned, 42);
  compare(series, before, pinned.window);
  std::mt19937 random(123);
  for (const int width : {1, 2, 100, 500000}) {
    live.window = width;
    for (unsigned batch = 0; batch < 12; ++batch) {
      for (unsigned i = 0; i < 120; ++i) {
        const auto id = 5000 + random() % 10000, n = random() % 13;
        if (counts.emplace(id, n).second) live.add(42, id, n);
      }
      series.update(live, 42);
      compare(series, counts, width);
      check(series.update(live, 42) == 0);
    }
  }
  TimeframeTracks::Series final;
  final.update(live, 42);
  compare(final, counts, live.window);
  std::cout << "MOSAIX snapshot history OK\n";
}
