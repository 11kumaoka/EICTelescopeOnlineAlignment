#pragma once

#include "SnapshotWriter.h"
#include <TH1D.h>
#include <mutex>
#include <set>

class JApplication;

namespace mosaix::monitoring {

// Both event levels commit under this mutex. Only the Timeslice processor
// owns the writer and performs final ROOT output.
struct MonitoringState {
  std::mutex mutex;
  Snapshot totals;
  explicit MonitoringState(unsigned count = mosaix_layers::legacyCount) : x(count), y(count) {}
  std::vector<std::unique_ptr<TH1D>> x, y;
  std::unique_ptr<TH1D> chi2, ratio, ndf, measurements, multiplicity;

  struct Pending {
    std::set<std::uint64_t> children;
    std::uint64_t tracks = 0;
  };
  std::map<std::pair<int, std::uint64_t>, Pending> pending;

  // Called under mutex, after JANA Fold releases the parent (also for zero children).
  void finishParent(int run, std::uint64_t id) {
    if (!totals.tracks) return;
    auto node = pending.extract(std::make_pair(run, id));
    const auto count = node.empty() ? 0 : node.mapped().tracks;
    totals.timeframeTracks.add(run, id, count);
  }

  void checkMask(unsigned mask) {
    if (!mask || mask >> x.size())
      throw std::runtime_error("MOSAIX monitoring mask exceeds detector layout");
    if (totals.activeLayerMask && totals.activeLayerMask != mask)
      throw std::runtime_error("MOSAIX active layer mask changed during monitoring");
    totals.activeLayerMask = mask;
  }

  template <typename Visitor>
  void visitTracks(Visitor visit) const {
    if (!totals.tracks) return;
    for (unsigned i = 0; i < x.size(); ++i) {
      visit(*x[i]);
      visit(*y[i]);
    }
    visit(*chi2);
    visit(*ratio);
    visit(*ndf);
    visit(*measurements);
    visit(*multiplicity);
  }
};

void configureTracks(JApplication* app, const std::shared_ptr<MonitoringState>& state);

} // namespace mosaix::monitoring
