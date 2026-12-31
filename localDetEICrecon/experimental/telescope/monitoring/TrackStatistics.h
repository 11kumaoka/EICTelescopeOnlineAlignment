#pragma once

#include "../MosaixLayout.h"

#include <vector>
#include <cstdint>
#include <map>
#include <string>
#include <nlohmann/json.hpp>

namespace mosaix::monitoring {

struct Moments {
  std::uint64_t count = 0;
  double sum = 0, sum_squares = 0;
  void add(double value) {
    ++count;
    sum += value;
    sum_squares += value * value;
  }
  NLOHMANN_DEFINE_TYPE_INTRUSIVE(Moments, count, sum, sum_squares)
};

struct TrackStatistics {
  std::uint64_t events = 0, tracks = 0, invalid_ndf = 0;
  Moments chi2_ndf;
  explicit TrackStatistics(unsigned count = mosaix_layers::legacyCount)
      : residual_x_um(count), residual_y_um(count) {}
  std::vector<Moments> residual_x_um, residual_y_um;

  void addFit(double chi2, int ndf) {
    ++tracks;
    if (ndf > 0) chi2_ndf.add(chi2 / ndf);
    else ++invalid_ndf;
  }
  NLOHMANN_DEFINE_TYPE_INTRUSIVE(TrackStatistics, events, tracks, invalid_ndf, chi2_ndf,
                                residual_x_um, residual_y_um)
};

// Decimal run number, then decimal version or "unassigned".
using TrackSummary = std::map<std::string, std::map<std::string, TrackStatistics>>;

} // namespace mosaix::monitoring
