#include "../monitoring/MapChanges.h"
#include <algorithm>

struct Map {
  std::array<double, 130> bins{};
  const char* GetName() const { return "hit_xy_l0"; }
  double GetEntries() const { return 6; }
  const double* GetArray() const { return bins.data(); }
  void GetStats(double* stats) const { std::fill_n(stats, 7, 2.5); }
};

int main() {
  mosaix::monitoring::MapChanges changes;
  Map hist;
  for (int i : {129, 63, 0, 64, 64, 129}) {
    ++hist.bins[i];
    changes.mark(hist.bins.size(), i);
  }
  const auto patch = changes.take(hist);
  if (patch.words.size() != 12 || patch.entries != 6 || patch.name != hist.GetName() ||
      patch.stats.back() != 2.5 || !changes.take(hist).words.empty()) return 1;
  std::size_t i = 0;
  for (unsigned bin : {0u, 63u, 64u, 129u}) {
    const auto bits = (std::uint64_t(patch.words[i+2]) << 32) | patch.words[i+1];
    if (patch.words[i] != bin || std::bit_cast<double>(bits) != hist.bins[bin]) return 1;
    i += 3;
  }
  changes.mark(hist.bins.size(), 63);
  changes.clear();
  if (!changes.take(hist).words.empty()) return 1;
  try {
    changes.mark(hist.bins.size(), 130);
    return 1;
  } catch (const std::out_of_range&) {}
}
