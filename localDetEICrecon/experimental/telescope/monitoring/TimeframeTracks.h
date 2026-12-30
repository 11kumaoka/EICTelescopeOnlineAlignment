#pragma once

#include <algorithm>
#include <cstdint>
#include <limits>
#include <map>
#include <memory>
#include <stdexcept>
#include <utility>
#include <vector>

namespace mosaix::monitoring {

// Each block holds only completed parents, including parents with zero tracks.
// Copying a snapshot under the event lock copies the block index, not every TF.
// A later completion can change any block, even one in a previous snapshot.
class TimeframeTracks {
  using Point = std::pair<std::uint64_t, std::uint64_t>;
  using Block = std::vector<Point>;
  using Blocks = std::map<std::uint64_t, std::shared_ptr<Block>>;
  std::map<int, Blocks> runs;
  std::uint64_t peak = 0;

public:
  int window = 100;

  void add(int run, std::uint64_t id, std::uint64_t count) {
    auto& block = runs[run][id / 1024];
    if (!block) block = std::make_shared<Block>();
    else if (block.use_count() > 1) block = std::make_shared<Block>(*block);
    auto pos = std::lower_bound(block->begin(), block->end(), id,
        [](const Point& point, std::uint64_t key) { return point.first < key; });
    if (pos != block->end() && pos->first == id)
      throw std::runtime_error("Duplicate MOSAIX parent in track monitoring");
    block->emplace(pos, id, count);
    peak = std::max(peak, count);
  }

  // Private to the writer thread. Retaining block references both identifies
  // the unchanged prefix and guarantees copy-on-write on the next insertion.
  struct Series {
    std::vector<double> ids, counts, means;
    std::vector<std::shared_ptr<const Block>> previous;
    int width = 0;

    // Return the number of points recomputed. A late TF shifts the trailing
    // means, so start again at the first changed block, not the last TF ID.
    std::size_t update(const TimeframeTracks& history, int run) {
      const auto& blocks = history.runs.at(run);
      if (history.window < 1) throw std::invalid_argument("Invalid TF mean window");
      if (history.peak >= std::numeric_limits<int>::max() - 2)
        throw std::overflow_error("Too many tracks per MOSAIX timeframe");
      const auto window = static_cast<std::size_t>(history.window);
      std::size_t kept = 0, start = 0;
      auto next = blocks.begin();
      while (width == history.window && next != blocks.end() && kept < previous.size() &&
             previous[kept] == next->second) {
        start += next->second->size();
        ++kept;
        ++next;
      }
      if (next == blocks.end() && kept == previous.size()) return 0;
      width = history.window;
      previous.resize(kept);
      ids.resize(start);
      counts.resize(start);
      means.resize(start);
      // Counts are bounded by ROOT's integer bin count and exact as doubles.
      std::uint64_t sum = 0;
      for (auto i = start - std::min(start, window); i < start; ++i)
        sum += static_cast<std::uint64_t>(counts[i]);
      for (; next != blocks.end(); ++next) {
        for (const auto& [id, n] : *next->second) {
          sum += n;
          if (counts.size() >= window)
            sum -= static_cast<std::uint64_t>(counts[counts.size() - window]);
          ids.push_back(id);
          counts.push_back(n);
          means.push_back(static_cast<double>(sum) / std::min(window, counts.size()));
        }
        previous.push_back(next->second);
      }
      return counts.size() - start;
    }
  };

  using Cache = std::map<int, Series>;
  void write(Cache& cache) const;
  void write() const { Cache final; write(final); }
};

} // namespace mosaix::monitoring
