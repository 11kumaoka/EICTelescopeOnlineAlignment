#pragma once

#include "SnapshotWriter.h"
#include <TH1D.h>
#include <mutex>

class JApplication;

namespace mosaix::monitoring {

// Both event levels commit under this mutex. Only the Timeslice processor
// owns the writer and performs final ROOT output.
struct MonitoringState {
  std::mutex mutex;
  Snapshot totals;
  std::array<std::unique_ptr<TH1D>, 6> x, y;
  std::unique_ptr<TH1D> chi2, ratio, ndf, measurements, multiplicity;

  void checkMask(unsigned mask) {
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
