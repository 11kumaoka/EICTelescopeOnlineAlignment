#pragma once

#include "MosaixClusterLinks.h"
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4eic/TrackerHitCollection.h>

namespace eicrecon::telescope::splitting {

// The parent Timeslice outlives all its PhysicsEvents. Capture its already
// populated inputs in Unfold so sibling audits never invoke a parent factory
// concurrently with JANA populating the next child's inputs.
struct MosaixParentHitView {
  const edm4eic::RawTrackerHitCollection* raw;
  const edm4eic::TrackerHitCollection* rec;
  const MosaixClusterLinks* links;
};

} // namespace eicrecon::telescope::splitting
