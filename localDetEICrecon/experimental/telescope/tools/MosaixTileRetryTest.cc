// SPDX-License-Identifier: LGPL-3.0-or-later
#include "../algorithms/tracking/MosaixCkfDiagnostics.h"
#include <stdexcept>

#ifdef MOSAIX_RUN93_FULL_SEARCH
#include "../algorithms/tracking/MosaixNavigator.h"
#include <Acts/Surfaces/PlaneSurface.hpp>
#include <Acts/Surfaces/RectangleBounds.hpp>
#endif

using namespace eicrecon::telescope;

static void check(bool ok, const char* why) {
  if (!ok) throw std::runtime_error(why);
}

#ifdef MOSAIX_RUN93_FULL_SEARCH
static void checkFiniteTile() {
  const auto context = Acts::GeometryContext::dangerouslyDefaultConstruct();
  const auto tile = Acts::Surface::makeShared<Acts::PlaneSurface>(
      Acts::Transform3::Identity(), std::make_shared<Acts::RectangleBounds>(1., 2.));
  const auto id = Acts::GeometryIdentifier{}.withSensitive(1);
  tile->assignGeometryId(id);
  // Isolate the sensitive-plane step. No volume search or DD4hep input is
  // necessary here, and no navigator state is shared between directions.
  auto visit = [&](std::vector<std::uint64_t> targets, double offset, double sign) {
    MosaixNavigator nav(Acts::TryAllNavigator::Config{}, std::move(targets));
    auto state = nav.makeState(MosaixNavigator::Options(context));
    state.navigationCandidates.emplace_back(*tile, Acts::BoundaryTolerance::None());
    nav.configureTiles(state);
    const Acts::Vector3 start(1. + offset, 0., -sign);
    const Acts::Vector3 direction(0., 0., sign);
    const auto target = nav.nextTarget(state, start, direction);
    if (target.isNone()) return false;
    nav.handleSurfaceReached(state, start + direction, direction, target.surface());
    return nav.currentSurface(state) == tile.get();
  };
  for (double sign : {-1., 1.}) {
    check(visit({}, -0.01, sign), "in-bounds tile lost");
    check(!visit({}, 0.02078, sign), "baseline accepted an out-of-bounds point");
    check(!visit({id.value()+1}, 0.02078, sign), "tolerance propagated to an unseeded tile");
    check(visit({id.value()}, 0.02078, sign), "TF 99906 L0 edge not recovered");
    check(visit({id.value()}, 0.01591, sign), "TF 99906 L3 edge not recovered");
    check(!visit({id.value()}, 0.101, sign), "tolerance leaked beyond 100 um");
  }
}
#endif

int main() {
  check(!MosaixTileRetry::parse("0") && MosaixTileRetry::parse("1") &&
        MosaixTileRetry::parse(""), "retry switches");
  bool threw = false;
  try { MosaixTileRetry::parse("yes"); } catch (const std::invalid_argument&) { threw = true; }
  check(threw, "unknown retry mode");
  MosaixTileRetry r;
  for (unsigned i=1; i<=4; ++i) check(r.add(i, 100+i, true, true), "valid hit");
  check(!r.eligible(), "in-bounds seed retried");
  check(!r.add(5, 105, false, false), "distant crossing");
  check(!r.add(4, 105, false, true), "duplicate index");
  check(!r.add(5, 104, false, true), "duplicate tile");
  check(r.add(5, 105, false, true) && r.eligible(), "five-point edge");
  check(!r.coveredBy({1,2,3,4,6}), "missing edge hit");
  check(r.coveredBy({6,5,4,3,2,1}), "reversed track with extra measurement");
  MosaixPassMatches matches;
  check(!matches.duplicate({1,2,3,4}, {5}, false), "baseline unexpectedly suppressed");
  check(!matches.covers(r), "outlier counted as hit");
  check(!matches.duplicate({5,4,3,2,1}, {}, true), "five hits improve on four");
  check(matches.covers(r), "already reconstructed path would be retried");
  check(matches.duplicate({1,2,3,4,5}, {}, true), "retry duplicated original");
  check(r.add(6, 106, true, true) && !r.eligible(), "six-point retry");
  check(r.eligible(7) && !r.eligible(5), "six-point retry requires a seven-plane geometry");
  MosaixTileRetry shortPath;
  for (unsigned i=1; i<=3; ++i) check(shortPath.add(i, 100+i, i!=1, true), "short seed hit");
  check(!shortPath.eligible(), "three-point retry");
  check(shortPath.add(4, 104, true, true) && shortPath.eligible(), "four-point edge");
#ifdef MOSAIX_RUN93_FULL_SEARCH
  checkFiniteTile();
#endif
}
