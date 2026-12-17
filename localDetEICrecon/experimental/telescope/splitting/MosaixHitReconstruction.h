#pragma once

#include "MosaixClusterLinks.h"
#include "MosaixHitReconstructionConfig.h"
#include "MosaixTimeframeInfo.h"
#include <algorithms/tracking/TrackerHitReconstruction.h>

namespace eicrecon::telescope::splitting {

// MOSAIX extension: overload the final SVT process with exact window metadata
// and a many-to-one relation. Reuse its geometry, covariance and time conversion.
class MosaixHitReconstruction : public TrackerHitReconstruction {
public:
  using TrackerHitReconstruction::TrackerHitReconstruction;
  using Info = eic::telescope::streaming::MosaixTimeframeInfo;
  void process(const Input&, const Output&, const Info&, MosaixClusterLinks&) const;
};
}
