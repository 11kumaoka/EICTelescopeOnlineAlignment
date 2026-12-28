// Compare production seed paths on paired samples. No CKF, filtering or fitting.
#include "TrackCandidateFinder.h"
#include <algorithm>
#include <array>
#include <iostream>
#include <stdexcept>
#include <vector>

using Finder = eicrecon::telescope::splitting::TrackCandidateFinder;
using Event = std::vector<Finder::Hit>;

struct Counts {
  size_t events = 0, withSeeds = 0, seeds = 0, withSix = 0, six = 0, exact = 0;
  void add(const std::vector<std::vector<size_t>>& paths, size_t background, bool injected) {
    ++events;
    withSeeds += !paths.empty();
    seeds += paths.size();
    bool hasSix = false;
    for (const auto& path : paths) {
      if (path.size() != 6) continue;
      ++six;
      hasSix = true;
      // The last six hit IDs, one on each plane, belong to the injected line.
      exact += injected && std::all_of(path.begin(), path.end(), [&](size_t id){ return id >= background; });
    }
    withSix += hasSix;
  }
};

void compare(const Event& hits, std::array<Counts, 2>& stats, bool injected = false) {
  const auto old = Finder::seedPaths(hits, {}, false);
  const auto recovered = Finder::seedPaths(hits, {}, true);
  if (old.size() > recovered.size() || !std::equal(old.begin(), old.end(), recovered.begin()) ||
      !std::all_of(recovered.begin()+old.size(), recovered.end(), [](const auto& path){return path.size()==6;}))
    throw std::runtime_error("Recovery changed existing seeds or added a short seed");
  const auto background = hits.size() - (injected ? 6 : 0);
  stats[0].add(old, background, injected);
  stats[1].add(recovered, background, injected);
}

int main() {
  std::ios::sync_with_stdio(false);
  std::cin.tie(nullptr);
  size_t n = 0;
  if (!(std::cin >> n) || n < 6) return 1;
  std::vector<Event> measured(n);
  std::vector<size_t> tf(n);
  std::array<std::array<Counts, 2>, 3> stats{};
  for (size_t i=0; i<n; ++i) {
    size_t count;
    if (!(std::cin >> tf[i] >> count)) return 1;
    for (size_t id=0; id<count; ++id) {
      Finder::Hit h{id,0,0,0,0,0,50000};
      if (!(std::cin >> h.layer >> h.x >> h.y >> h.z)) return 1;
      measured[i].push_back(h);
    }
    compare(measured[i], stats[0]);
  }
  for (size_t i=0; i<n; ++i) {
    Event mixed;
    std::array<size_t, 6> donors{};
    for (size_t layer=0; layer<6; ++layer) {
      // A circular shift per plane preserves the full occupancy distribution
      // of that plane, including empty layers, over the whole sample.
      const size_t donor = (i + layer*n/6) % n;
      donors[layer] = tf[donor];
      for (auto h : measured[donor]) if (h.layer == layer) {
        h.hitId = mixed.size();
        mixed.push_back(h);
      }
    }
    std::sort(donors.begin(), donors.end());
    if (std::adjacent_find(donors.begin(), donors.end()) != donors.end())
      throw std::runtime_error("Repeated donor TF in control sample");
    compare(mixed, stats[1]);
    for (size_t layer=0; layer<6; ++layer) {
      Finder::Hit h{mixed.size(),layer,0,0,0,0,50000};
      if (!(std::cin >> h.x >> h.y >> h.z)) return 1;
      mixed.push_back(h);
    }
    compare(mixed, stats[2], true);
  }
  for (const auto& sample : stats)
    for (const auto& c : sample)
      std::cout << c.events << ' ' << c.withSeeds << ' ' << c.seeds << ' '
                << c.withSix << ' ' << c.six << ' ' << c.exact << '\n';
}
