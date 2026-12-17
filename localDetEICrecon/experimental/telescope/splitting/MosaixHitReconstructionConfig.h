#pragma once
#include <algorithms/tracking/TrackerHitReconstructionConfig.h>

namespace eicrecon::telescope::splitting {
// MOSAIX extension: preserve SVT defaults and opt in only on this factory.
struct MosaixHitReconstructionConfig : TrackerHitReconstructionConfig {
  bool enableClustering = false;
};
}
