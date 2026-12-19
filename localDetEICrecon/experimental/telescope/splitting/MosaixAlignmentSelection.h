#pragma once

#include <bitset>
#include <vector>

namespace eicrecon::telescope {

enum class AlignmentDecision { Accepted, Outlier, InvalidState, MeasurementCount, DuplicateLayer };

struct MosaixAlignmentDecisions {
  // One entry per resolved track, in input order.
  std::vector<AlignmentDecision> values;
};

// Layer lookup returns an empty optional for an invalid measurement association.
template <typename Track, typename LayerLookup>
AlignmentDecision alignmentDecision(const Track& track, LayerLookup layerOf,
                                    unsigned requiredMask = 0x3f) {
  const std::bitset<6> required(requiredMask);
  if (track.nOutliers() != 0) return AlignmentDecision::Outlier;
  std::bitset<6> layers;
  unsigned count = 0;
  bool invalid = false;
  for (const auto state : track.trackStatesReversed()) {
    if (state.typeFlags().isOutlier()) return AlignmentDecision::Outlier;
    if (!state.typeFlags().isMeasurement()) continue;
    ++count;
    const auto layer = layerOf(state);
    if (!layer || *layer >= layers.size()) invalid = true;
    else layers.set(*layer);
  }
  if (invalid || count != track.nMeasurements()) return AlignmentDecision::InvalidState;
  if (count != required.count()) return AlignmentDecision::MeasurementCount;
  if (layers != required) return AlignmentDecision::DuplicateLayer;
  return AlignmentDecision::Accepted;
}

} // namespace eicrecon::telescope
