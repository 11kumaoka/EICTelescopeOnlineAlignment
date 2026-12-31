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
           unsigned minimum = 0, bool requireEndpoints = false, unsigned maxOutliers = 0) {
  std::vector<D> actual;
  for (const auto& track : tracks) {
    actual.push_back(alignmentDecision(track, [](State state) -> std::optional<unsigned> {
      if (state.layer < 0) return std::nullopt;
      return state.layer;
    }, mask, minimum, requireEndpoints, maxOutliers));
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
  outside.states.front().layer = 7;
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
    auto recovered = partial;
    recovered.states.push_back({missing, true, false});
    recovered.outliers = 1;
    check({recovered}, {D::Outlier}, 63, 5, true);
    check({recovered}, {D::Outlier}, 63, 5, false, 1);
    check({recovered}, {D::Outlier}, 63, 0, true, 1);
    check({recovered}, {D::Outlier}, 31, 5, true, 1);
    check({recovered}, {missing == 0 || missing == 5 ? D::MissingEndpoint : D::Accepted}, 63, 5, true, 1);
    recovered.states.back().layer = recovered.states.front().layer;
    check({recovered}, {D::DuplicateLayer}, 63, 5, true, 1);
    recovered.states.back().layer = -1;
    check({recovered}, {D::InvalidState}, 63, 5, true, 1);
    recovered.states.pop_back();
    check({recovered}, {D::InvalidState}, 63, 5, true, 1);
  }
  const Track four{{{0}, {1}, {2}, {3}}, 4};
  check({four}, {D::Accepted}, 0x0f);
  const Track sparse{{{1},{3},{4},{6}}, 4};
  const Track sparseRecovered{{{1},{2,true,false},{3},{4},{6}}, 4, 1};
  const Track sparseWrong{{{1},{0,true,false},{3},{4},{6}}, 4, 1};
  const Track sparseNoEnd{{{1},{2},{3},{4}}, 4};
  check({sparse, sparseRecovered, sparseWrong, sparseNoEnd},
        {D::Accepted, D::Accepted, D::InvalidState, D::MissingEndpoint}, 0x5e, 4, true, 1);
  check({sparseRecovered}, {D::Accepted}, 0x7e, 4, true, 1);
  const Track sparseSix{{{0}, {1}, {2}, {4}, {5}, {6}}};
  const Track sparseFive{{{0}, {1}, {2}, {4}, {5}}, 5};
  auto sparseMiddle = sparseSix;
  sparseMiddle.measurements = 5;
  sparseMiddle.outliers = 1;
  sparseMiddle.states[2] = {2, true, false};
  check({sparseSix, sparseFive, full}, {D::Accepted, D::MeasurementCount, D::DuplicateLayer}, 0x77);
  check({sparseSix, sparseFive, sparseMiddle},
        {D::Accepted, D::MissingEndpoint, D::Accepted}, 0x77, 5, true, 1);
  const Track seven{{{0},{1},{2},{3},{4},{5},{6}}, 7};
  check({seven,full}, {D::Accepted, D::MissingEndpoint}, 0x7f, 6, true);
  check({seven,full}, {D::Accepted, D::MeasurementCount}, 0x7f);
  auto fourTwo = four;
  fourTwo.outliers = 2;
  fourTwo.states.push_back({4, true, false});
  fourTwo.states.push_back({5, true, false});
  check({full, four, fourTwo, duplicateFive, flagged, reported, broken},
        {D::Accepted, D::MeasurementCount, D::Outlier, D::DuplicateLayer, D::InvalidState, D::Outlier,
         D::InvalidState}, 63, 5, true, 1);
  check({full, four, duplicateFive, flagged},
        {D::Accepted, D::MeasurementCount, D::DuplicateLayer, D::Outlier}, 63, 5);
  check({full, four, duplicateFive, flagged, reported, broken},
        {D::Accepted, D::MeasurementCount, D::DuplicateLayer, D::Outlier, D::Outlier,
         D::InvalidState}, 63, 5, true);
  check({five, full, wrongFive, duplicateFive},
        {D::Accepted, D::MeasurementCount, D::DuplicateLayer, D::DuplicateLayer}, 0x1f);
}
