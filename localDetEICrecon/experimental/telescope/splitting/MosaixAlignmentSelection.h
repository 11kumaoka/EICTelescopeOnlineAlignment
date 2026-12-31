#pragma once

#include "../MosaixLayout.h"

#include <bit>
#include <bitset>
#include <cstddef>
#include <vector>

namespace eicrecon::telescope {

enum class AlignmentDecision { Accepted, Outlier, InvalidState, MeasurementCount, DuplicateLayer,
                               MissingEndpoint, NonFiniteDerivative };

struct MosaixAlignmentDecisions {
  // One entry per resolved track, in input order.
  std::vector<AlignmentDecision> values;
  // First failed element per rejected track. The strings are literal names,
  // never raw NaN or infinity values in the JSON journal.
  struct DerivativeFailure {
    std::size_t resolvedIndex;
    unsigned layer;
    const char* matrix;
    int row, column;
    const char* kind;
  };
  std::vector<DerivativeFailure> derivativeFailures;
};

// Layer lookup returns an empty optional for an invalid measurement association.
template <typename Track, typename LayerLookup>
AlignmentDecision alignmentDecision(const Track& track, LayerLookup layerOf,
                                    unsigned requiredMask = mosaix_layers::legacyMask, unsigned minimum = 0,
                                    bool requireEndpoints = false, unsigned maxOutliers = 0) {
  const std::bitset<mosaix_layers::maxCount> required(requiredMask);
  if (requiredMask > mosaix_layers::maxMask || required.count() < 4)
    return AlignmentDecision::InvalidState;
  // Excluded points never count as measurements. Both endpoints of the
  // tracking mask must remain measured when recovering a middle outlier.
  const bool recovery = maxOutliers == 1 && minimum >= 4 && minimum < required.count() && requireEndpoints;
  if (track.nOutliers() && (!recovery || track.nOutliers() != 1 ||
                           track.nMeasurements() < minimum || track.nMeasurements() >= required.count()))
    return AlignmentDecision::Outlier;
  std::bitset<mosaix_layers::maxCount> layers, excluded;
  unsigned count = 0, outliers = 0;
  bool invalid = false;
  for (const auto state : track.trackStatesReversed()) {
    if (state.typeFlags().isOutlier()) {
      if (!recovery || ++outliers > 1) return AlignmentDecision::Outlier;
      const auto layer = layerOf(state);
      if (!layer || *layer >= excluded.size() || !required.test(*layer)) invalid = true;
      else excluded.set(*layer);
      continue;
    }
    if (!state.typeFlags().isMeasurement()) continue;
    ++count;
    const auto layer = layerOf(state);
    if (!layer || *layer >= layers.size()) invalid = true;
    else layers.set(*layer);
  }
  if (invalid || count != track.nMeasurements() || outliers != track.nOutliers())
    return AlignmentDecision::InvalidState;
  if (count < (minimum ? minimum : required.count()) || count > required.count()) return AlignmentDecision::MeasurementCount;
  if (layers.count() != count || (layers & ~required).any() || (layers & excluded).any())
    return AlignmentDecision::DuplicateLayer;
  if (requireEndpoints && (!layers.test(std::countr_zero(requiredMask)) ||
                           !layers.test(std::bit_width(requiredMask) - 1)))
    return AlignmentDecision::MissingEndpoint;
  return AlignmentDecision::Accepted;
}

} // namespace eicrecon::telescope
