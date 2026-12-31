// Created by Dmitry Romanov
// Subject to the terms in the LICENSE file found in the top-level directory.
//

#pragma once

#include <vector>
#ifdef MOSAIX_RUN93_FULL_SEARCH
#include "../../MosaixLayout.h"
#endif

namespace eicrecon::telescope {
struct CKFTrackingConfig {
  bool electronHypothesis = false; // Upstream pion default; explicit electron test override.
  std::vector<double> etaBins                    = {};
  std::vector<double> chi2CutOff                 = {15.};
  std::vector<std::size_t> numMeasurementsCutOff = {10};

  std::size_t numMeasurementsMin = 4;
#ifdef MOSAIX_RUN93_FULL_SEARCH
  unsigned physicalLayers = mosaix_layers::legacyCount;
#endif
};
} // namespace eicrecon::telescope
