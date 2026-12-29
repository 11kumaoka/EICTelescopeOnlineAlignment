// Compare production seed paths on paired samples. No CKF, filtering or fitting.
#include "TrackCandidateFinder.h"
#include <algorithm>
#include <array>
#include <bit>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

using Finder = eicrecon::telescope::splitting::TrackCandidateFinder;
using Event = std::vector<Finder::Hit>;

struct Counts {
  size_t events = 0, withSeeds = 0, seeds = 0, withSix = 0, exact = 0;
  std::array<size_t, 7> lengths{};
  void add(const std::vector<std::vector<size_t>>& paths, size_t background, size_t injected) {
    ++events;
    withSeeds += !paths.empty();
    seeds += paths.size();
    const auto previousSix = lengths[6];
    for (const auto& path : paths) {
      ++lengths.at(path.size());
      // Injected IDs form the suffix. A path with extra background hits
      // or only a subset of the injected line is not a complete match.
      exact += path.size() == injected &&
               std::all_of(path.begin(), path.end(), [&](size_t id){ return id >= background; });
    }
    withSix += lengths[6] > previousSix;
  }
};

using Trials = std::array<Counts, 3>;
void compare(const Event& hits, Trials& stats, Finder::ConfigT cfg, size_t injected = 0) {
  const auto old = Finder::seedPaths(hits, cfg, false);
  cfg.shortSeeds = false;
  const auto recovered = Finder::seedPaths(hits, cfg, true);
  cfg.shortSeeds = true;
  const auto extended = Finder::seedPaths(hits, cfg, true);
  // Existing six-point recovery may insert paths between the preferred
  // and full radii. New short paths must follow every original seed.
  for (const auto& path : old)
    if (std::find(recovered.begin(), recovered.end(), path) == recovered.end())
      throw std::runtime_error("Legacy recovery lost a baseline seed");
  if (recovered.size() > extended.size() || !std::equal(recovered.begin(), recovered.end(), extended.begin()))
    throw std::runtime_error("Short recovery reordered a seed");
  for (auto it = extended.begin()+recovered.size(); it != extended.end(); ++it)
    if ((it->size()!=4 && it->size()!=5) || std::find(extended.begin(), it, *it)!=it)
      throw std::runtime_error("Invalid additional seed");
  const auto background = hits.size() - injected;
  stats[0].add(old, background, injected);
  stats[1].add(recovered, background, injected);
  stats[2].add(extended, background, injected);
}

int main(int argc, char** argv) {
  std::ios::sync_with_stdio(false);
  std::cin.tie(nullptr);
  Finder::ConfigT cfg;
  if (argc == 3) {
    cfg.maxResidual = std::stod(argv[1]);
    cfg.preferredSeedResidual = std::stod(argv[2]);
  } else if (argc != 1) return 1;
  size_t n = 0;
  if (!(std::cin >> n) || n < 6) return 1;
  std::vector<Event> measured(n);
  std::vector<size_t> tf(n);
  std::array<Trials, 5> stats{};
  for (size_t i=0; i<n; ++i) {
    size_t count;
    if (!(std::cin >> tf[i] >> count)) return 1;
    for (size_t id=0; id<count; ++id) {
      Finder::Hit h{id,0,0,0,0,0,50000};
      if (!(std::cin >> h.layer >> h.x >> h.y >> h.z)) return 1;
      measured[i].push_back(h);
    }
    compare(measured[i], stats[0], cfg);
  }
  // Keep the mixed background intact and remove only truth points. Cycle
  // through all 15 two-plane omissions and all six single-plane omissions.
  std::array<std::vector<unsigned>, 7> masks;
  for (unsigned m=0; m<64; ++m) masks[std::popcount(m)].push_back(m);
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
    compare(mixed, stats[1], cfg);
    std::array<Finder::Hit, 6> line{};
    for (auto& h : line) if (!(std::cin >> h.x >> h.y >> h.z)) return 1;
    const auto background = mixed.size();
    for (size_t count=4; count<=6; ++count) {
      mixed.resize(background);
      const auto mask = masks[count][i % masks[count].size()];
      for (size_t layer=0; layer<6; ++layer) if (mask & (1u<<layer)) {
        const auto& h = line[layer];
        mixed.push_back({mixed.size(),layer,h.x,h.y,h.z,0,50000});
      }
      compare(mixed, stats[count-2], cfg, count);
    }
  }
  for (const auto& sample : stats)
    for (const auto& c : sample)
      std::cout << c.events << ' ' << c.withSeeds << ' ' << c.seeds << ' '
                << c.withSix << ' ' << c.lengths[6] << ' ' << c.exact << ' '
                << c.lengths[4] << ' ' << c.lengths[5] << '\n';
}
