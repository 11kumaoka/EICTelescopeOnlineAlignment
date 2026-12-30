#pragma once

#include <array>
#include <bit>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace mosaix::monitoring {

// All spatial maps are unweighted TH2D with fixed axes. Track one bit per
// global ROOT bin, including both flow bins, without retaining a second TH2.
struct MapPatch {
  std::string name;
  double entries;
  std::array<double, 7> stats;
  // One little-endian uint32 global index followed by one IEEE double.
  std::vector<std::uint32_t> words;
};

class MapChanges {
  std::vector<std::uint64_t> dirty;
public:
  void mark(int cells, int bin) {
    if (bin < 0 || bin >= cells) throw std::out_of_range("Invalid MOSAIX map bin");
    if (dirty.empty()) dirty.resize((static_cast<std::size_t>(cells) + 63) / 64);
    dirty[bin / 64] |= std::uint64_t(1) << (bin % 64);
  }
  void clear() { for (auto& bits : dirty) bits = 0; }

  template<class Map>
  MapPatch take(const Map& hist) {
    static_assert(std::endian::native == std::endian::little);
    MapPatch patch{hist.GetName(), hist.GetEntries(), {}, {}};
    hist.GetStats(patch.stats.data());
    const double* array = hist.GetArray();
    for (std::size_t i = 0; i < dirty.size(); ++i) {
      auto bits = dirty[i];
      while (bits) {
        auto bin = static_cast<std::uint32_t>(i * 64 + std::countr_zero(bits));
        const auto value = std::bit_cast<std::uint64_t>(array[bin]);
        patch.words.push_back(bin);
        patch.words.push_back(static_cast<std::uint32_t>(value));
        patch.words.push_back(static_cast<std::uint32_t>(value >> 32));
        bits &= bits - 1;
      }
      dirty[i] = 0;
    }
    return patch;
  }
};

} // namespace mosaix::monitoring
