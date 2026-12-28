#include "MosaixAlignmentSelection.h"

#include <optional>
#include <stdexcept>

namespace {
using namespace eicrecon::telescope;
using D = AlignmentDecision;

struct State {
  int layer;
  bool outlier = false;
  bool measurement = true;
  const State& typeFlags() const { return *this; }
  bool isOutlier() const { return outlier; }
  bool isMeasurement() const { return measurement; }
};

struct Track {
  std::vector<State> states;
  unsigned measurements = 6;
  unsigned outliers = 0;
  unsigned nMeasurements() const { return measurements; }
  unsigned nOutliers() const { return outliers; }
  const auto& trackStatesReversed() const { return states; }
};

void check(const std::vector<Track>& tracks, const std::vector<D>& expected, unsigned mask = 0x3f,
           unsigned minimum = 0, bool requireEndpoints = false) {
  std::vector<D> actual;
  for (const auto& track : tracks) {
    actual.push_back(alignmentDecision(track, [](State state) -> std::optional<unsigned> {
      if (state.layer < 0) return std::nullopt;
      return state.layer;
    }, mask, minimum, requireEndpoints));
  }
  if (actual != expected) throw std::runtime_error("Unexpected MOSAIX selection");
}
}

int main() {
  const Track full{{{5}, {4}, {-1, false, false}, {3}, {2}, {1}, {0}}};
  const Track five{{{0}, {1}, {2}, {3}, {4}}, 5};
  const Track duplicate{{{0}, {1}, {2}, {3}, {4}, {4}}};
  auto flagged = full;
  flagged.states.push_back({0, true, false});
  auto reported = full;
  reported.outliers = 1;
  auto broken = full;
  broken.states.front().layer = -1;
  auto outside = full;
  outside.states.front().layer = 6;
  auto inconsistent = five;
  inconsistent.measurements = 6;
  check({}, {});
  check({full, five, duplicate, flagged, reported, broken, outside, inconsistent, full},
        {D::Accepted, D::MeasurementCount, D::DuplicateLayer, D::Outlier, D::Outlier,
         D::InvalidState, D::InvalidState, D::InvalidState, D::Accepted});
  const Track wrongFive{{{0}, {1}, {2}, {3}, {5}}, 5};
  const Track duplicateFive{{{0}, {1}, {2}, {3}, {3}}, 5};
  for (int missing = 0; missing < 6; ++missing) {
    Track partial{{}, 5};
    for (int layer = 0; layer < 6; ++layer)
      if (layer != missing) partial.states.push_back({layer});
    check({partial}, {D::MeasurementCount});
    check({partial}, {missing == 0 || missing == 5 ? D::MissingEndpoint : D::Accepted}, 63, 5, true);
    check({partial}, {D::Accepted}, 63, 5);
  }
  const Track four{{{0}, {1}, {2}, {3}}, 4};
  check({full, four, duplicateFive, flagged},
        {D::Accepted, D::MeasurementCount, D::DuplicateLayer, D::Outlier}, 63, 5);
  check({full, four, duplicateFive, flagged, reported, broken},
        {D::Accepted, D::MeasurementCount, D::DuplicateLayer, D::Outlier, D::Outlier,
         D::InvalidState}, 63, 5, true);
  check({five, full, wrongFive, duplicateFive},
        {D::Accepted, D::MeasurementCount, D::DuplicateLayer, D::DuplicateLayer}, 0x1f);
}
