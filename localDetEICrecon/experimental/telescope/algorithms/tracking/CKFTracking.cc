// SPDX-License-Identifier: LGPL-3.0-or-later
// Copyright (C) 2022 - 2025 Whitney Armstrong, Wouter Deconinck, Dmitry Romanov, Shujie Li, Dmitry Kalinkin

#include "CKFTracking.h"
#include "MosaixCkfDiagnostics.h"
#ifdef MOSAIX_RUN93_FULL_SEARCH
#include "../../splitting/MosaixRecovery.h"
#include <edm4eic/TrackerHitCollection.h>
#endif
#include <cmath>
#include <stdexcept>

#include <Acts/Definitions/Algebra.hpp>
#include <Acts/Definitions/Common.hpp>
#include <Acts/Definitions/Direction.hpp>
#include <Acts/Definitions/TrackParametrization.hpp>
#include <Acts/Definitions/Units.hpp>
#if __has_include(<Acts/EventData/BoundTrackParameters.hpp>)
#include <Acts/EventData/BoundTrackParameters.hpp>
#else
#include <Acts/EventData/GenericBoundTrackParameters.hpp>
#endif
#include <Acts/EventData/MeasurementHelpers.hpp>
#include <Acts/EventData/TrackStatePropMask.hpp>
#include <Acts/Geometry/GeometryContext.hpp>
#include <Acts/Geometry/GeometryHierarchyMap.hpp>
#include <Acts/TrackFinding/CombinatorialKalmanFilterExtensions.hpp>
#include <Acts/Utilities/CalibrationContext.hpp>
#include <spdlog/common.h>
#include <algorithm>
#include <any>
#include <array>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <system_error>
#include <tuple>
#include <utility>
#if Acts_VERSION_MAJOR < 43
#include <Acts/Utilities/Iterator.hpp>
#endif
#include <Acts/EventData/ParticleHypothesis.hpp>
#include <Acts/EventData/ProxyAccessor.hpp>
#include <Acts/EventData/SourceLink.hpp>
#include <Acts/EventData/TrackContainer.hpp>
#include <Acts/EventData/TrackProxy.hpp>
#include <Acts/EventData/VectorMultiTrajectory.hpp>
#include <Acts/EventData/VectorTrackContainer.hpp>
#include <Acts/Geometry/GeometryIdentifier.hpp>
#include <Acts/Propagator/ActorList.hpp>
#include <Acts/Propagator/EigenStepper.hpp>
#include <Acts/Propagator/MaterialInteractor.hpp>
#include <Acts/Propagator/Navigator.hpp>
#include <Acts/Propagator/Propagator.hpp>
#include <Acts/Propagator/PropagatorOptions.hpp>
#include <Acts/Propagator/StandardAborters.hpp>
#include <Acts/Surfaces/BoundaryTolerance.hpp>
#include <Acts/Surfaces/PerigeeSurface.hpp>
#include <Acts/Surfaces/Surface.hpp>
#include <Acts/TrackFinding/TrackStateCreator.hpp>
#include <Acts/TrackFitting/GainMatrixUpdater.hpp>
#include <Acts/Utilities/Logger.hpp>
#include <Acts/Utilities/TrackHelpers.hpp>
#include <ActsExamples/EventData/GeometryContainers.hpp>
#include <ActsExamples/EventData/IndexSourceLink.hpp>
#include <ActsExamples/EventData/Track.hpp>
#include <boost/container/vector.hpp>
#include <edm4eic/Cov3f.h>
#include <edm4eic/Cov6f.h>
#include <edm4eic/Measurement2DCollection.h>
#include <edm4eic/TrackParametersCollection.h>
#include <edm4eic/TrackSeedCollection.h>
#include <edm4eic/unit_system.h>
#include <edm4hep/Vector2f.h>
#include <Eigen/Core>
#include <Eigen/Geometry>
#include <Eigen/LU> // IWYU pragma: keep
// IWYU pragma: no_include <Acts/Utilities/detail/ContextType.hpp>
// IWYU pragma: no_include <Acts/Utilities/detail/ContainerIterator.hpp>

#include <algorithms/tracking/ActsGeometryProvider.h>
#include "../../extensions/edm4eic/EDM4eicToActs.h"
#include "extensions/spdlog/SpdlogFormatters.h" // IWYU pragma: keep
#include "extensions/spdlog/SpdlogToActs.h"

namespace {

/// Calibrator that reads directly from edm4eic::Measurement2DCollection.
/// Also owns the geometry-ordered IndexSourceLink multiset built from the same collection.
class EDM4eicMeasurementSourceLinkCalibrator {
public:
  explicit EDM4eicMeasurementSourceLinkCalibrator(const edm4eic::Measurement2DCollection* meas2Ds)
      : m_meas2Ds(meas2Ds) {
    for (std::size_t index = 0; index < meas2Ds->size(); ++index) {
      m_orderedSourceLinks.emplace(Acts::GeometryIdentifier{(*meas2Ds)[index].getSurface()}, index);
    }
  }

  const ActsExamples::GeometryIdMultiset<ActsExamples::IndexSourceLink>&
  orderedSourceLinks() const {
    return m_orderedSourceLinks;
  }

  void calibrate(const Acts::GeometryContext& /*gctx*/, const Acts::CalibrationContext& /*cctx*/,
                 const Acts::SourceLink& sourceLink,
                 Acts::VectorMultiTrajectory::TrackStateProxy trackState) const {
    trackState.setUncalibratedSourceLink(Acts::SourceLink{sourceLink});
    const auto& idxSourceLink = sourceLink.get<ActsExamples::IndexSourceLink>();
    const auto& meas2D        = (*m_meas2Ds)[idxSourceLink.index()];

#if Acts_VERSION_MAJOR > 45 || (Acts_VERSION_MAJOR == 45 && Acts_VERSION_MINOR >= 2)
    Acts::Vector<2> loc       = Acts::Vector2::Zero();
    Acts::SquareMatrix<2> cov = Acts::SquareMatrix<2>::Zero();
#else
    Acts::ActsVector<2> loc       = Acts::Vector2::Zero();
    Acts::ActsSquareMatrix<2> cov = Acts::ActsSquareMatrix<2>::Zero();
#endif
    constexpr auto mm                       = Acts::UnitConstants::mm / edm4eic::unit::mm;
    constexpr auto mm2                      = mm * mm;
    loc[Acts::eBoundLoc0]                   = meas2D.getLoc().a * mm;
    loc[Acts::eBoundLoc1]                   = meas2D.getLoc().b * mm;
    cov(Acts::eBoundLoc0, Acts::eBoundLoc0) = meas2D.getCovariance().xx * mm2;
    cov(Acts::eBoundLoc1, Acts::eBoundLoc1) = meas2D.getCovariance().yy * mm2;
    cov(Acts::eBoundLoc0, Acts::eBoundLoc1) = meas2D.getCovariance().xy * mm2;
    cov(Acts::eBoundLoc1, Acts::eBoundLoc0) = meas2D.getCovariance().xy * mm2;

    trackState.allocateCalibrated(loc, cov);
    std::array<uint8_t, 2> indices{static_cast<uint8_t>(Acts::eBoundLoc0),
                                   static_cast<uint8_t>(Acts::eBoundLoc1)};
    trackState.setProjectorSubspaceIndices(indices);
  }

private:
  const edm4eic::Measurement2DCollection* m_meas2Ds;
  ActsExamples::GeometryIdMultiset<ActsExamples::IndexSourceLink> m_orderedSourceLinks;
};

// Capture the innovation before smoothing, including rejected candidates.
// Indices address MosaixMeasurements (one per RecHit). "states" is ordered
// in traversal order, with no interpolation for unvisited surfaces.
void inspectBranch(const ActsExamples::TrackContainer::TrackProxy& track,
                   eicrecon::telescope::MosaixCkfDiagnostics::Attempt& attempt) {
  attempt.measurements = track.nMeasurements();
  attempt.outliers = track.nOutliers();
  std::size_t count = 0;
  for (const auto state : track.trackStatesReversed()) {
    const auto index = count++;
    auto inspectSurface = [&](auto& visit) {
      visit.traversal = index;
      if (!state.hasReferenceSurface()) return;
      const auto& surface = state.referenceSurface();
      visit.surfaceId = std::to_string(surface.geometryId().value());
      if (!state.hasPredicted()) return;
      const Acts::Vector2 local = state.predicted().head<2>();
      if (!local.allFinite()) return;
      visit.predictedLocalMM = std::array<double,2>{local[0], local[1]};
      visit.insideBounds = surface.insideBounds(local, Acts::BoundaryTolerance::None());
    };
    if (!state.hasUncalibratedSourceLink()) {
      auto& visit = attempt.nonSourceStates.emplace_back();
      inspectSurface(visit);
      visit.hole = state.typeFlags().isHole();
      continue;
    }
    if (!state.typeFlags().isMeasurement() && !state.typeFlags().isOutlier()) continue;
    const auto link = state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>();
    auto& hit = attempt.states.emplace_back();
    inspectSurface(hit);
    hit.measurement = link.index();
    hit.chi2 = state.chi2();
    hit.outlier = state.typeFlags().isOutlier();
    if (state.hasPredicted() && state.hasCalibrated() && state.calibratedSize()==2) {
      const auto H = state.projectorSubspaceHelper<2>().projector();
      const Acts::Vector2 r = state.calibrated<2>() - H * state.predicted();
      const Acts::SquareMatrix2 cov = state.calibratedCovariance<2>() +
          H * state.predictedCovariance() * H.transpose();
      if (r.allFinite()) hit.residualMM = std::array<double,2>{r[0], r[1]};
      if (cov.allFinite())
        hit.innovationCovarianceMM2 = std::array<std::array<double,2>,2>{{
            {cov(0,0), cov(0,1)}, {cov(1,0), cov(1,1)}}};
      if (cov.allFinite() && cov(0,0)>0. && cov(1,1)>0.)
        hit.sigmaMM = std::array<double,2>{std::sqrt(cov(0,0)), std::sqrt(cov(1,1))};
    }
  }
  auto traversalOrder = [count](auto& visits) {
    std::reverse(visits.begin(), visits.end());
    for (auto& visit : visits) visit.traversal = count - 1 - visit.traversal;
  };
  traversalOrder(attempt.states);
  traversalOrder(attempt.nonSourceStates);
}

#ifdef MOSAIX_RUN93_FULL_SEARCH
// Evaluate the actual aligned surfaces in the event context. One measurement
// is produced per rec hit, in rec-hit order. Verify the PODIO relations before
// using their indices, even though missing relations cannot qualify for retry.
std::optional<eicrecon::telescope::MosaixTileRetry> edgeSeed(
    std::size_t index, const edm4eic::TrackSeed& seed,
    const ActsExamples::TrackParameters& initial, const edm4eic::Measurement2DCollection& measurements,
    const Acts::TrackingGeometry& geometry, const Acts::GeometryContext& gctx, unsigned physicalLayers) {
  using eicrecon::telescope::MosaixTileRetry;
  if (!MosaixTileRetry::retryLength(seed.getHits().size(), physicalLayers)) return std::nullopt;
  const auto start = initial.position(gctx);
  const auto direction = initial.direction();
  const auto edge = Acts::BoundaryTolerance::AbsoluteEuclidean(MosaixTileRetry::edgeMM);
  MosaixTileRetry retry;
  retry.seed = index;
  for (const auto hit : seed.getHits()) {
    const auto id = hit.getObjectID();
    if (id.index < 0 || static_cast<std::size_t>(id.index) >= measurements.size())
      return std::nullopt;
    const auto m = measurements.at(id.index);
    if (m.getHits().size() != 1 || m.getHits()[0].getObjectID() != id) return std::nullopt;
    const auto* surface = geometry.findSurface(Acts::GeometryIdentifier{m.getSurface()});
    if (!surface || !surface->geometryId().sensitive() ||
        !surface->insideBounds(Acts::Vector2(m.getLoc().a, m.getLoc().b),
                               Acts::BoundaryTolerance::None())) return std::nullopt;
    const auto crosses = [&](const Acts::BoundaryTolerance& bounds) {
      const auto hit = surface->intersect(gctx, start, direction, bounds).closest();
      return hit.isValid() && hit.pathLength() > 0.;
    };
    const bool inside = crosses(Acts::BoundaryTolerance::None());
    if (!retry.add(id.index, m.getSurface(), inside, inside || crosses(edge))) return std::nullopt;
  }
  if (!retry.eligible(physicalLayers)) return std::nullopt;
  return retry;
}
#endif

} // anonymous namespace

namespace eicrecon::telescope {

using namespace Acts::UnitLiterals;

#ifdef MOSAIX_RUN93_FULL_SEARCH
std::shared_ptr<::eicrecon::CKFTracking::CKFTrackingFunction> makeMosaixAllSurfaces(
    std::shared_ptr<const Acts::TrackingGeometry>,
    std::shared_ptr<const Acts::MagneticFieldProvider>, const Acts::Logger&, unsigned);
std::shared_ptr<::eicrecon::CKFTracking::CKFTrackingFunction> makeMosaixTileRetry(
    std::shared_ptr<const Acts::TrackingGeometry>,
    std::shared_ptr<const Acts::MagneticFieldProvider>, const Acts::Logger&,
    const MosaixTileRetry&);
#endif

void CKFTracking::init() {
  m_acts_logger = Acts::getDefaultLogger(
      "CKF", eicrecon::SpdlogToActsLevel(static_cast<spdlog::level::level_enum>(this->level())));

  // eta bins, chi2 and #sourclinks per surface cutoffs
  m_sourcelinkSelectorCfg = {
      {Acts::GeometryIdentifier(),
       {.etaBins               = m_cfg.etaBins,
        .chi2CutOff            = m_cfg.chi2CutOff,
        .numMeasurementsCutOff = {m_cfg.numMeasurementsCutOff.begin(),
                                  m_cfg.numMeasurementsCutOff.end()}}},
  };
#ifdef MOSAIX_RUN93_FULL_SEARCH
  m_trackFinderFunc = makeMosaixAllSurfaces(
      m_geoSvc->trackingGeometry(), m_geoSvc->getFieldProvider(), acts_logger(), m_cfg.physicalLayers);
#else
  m_trackFinderFunc = eicrecon::CKFTracking::makeCKFTrackingFunction(
      m_geoSvc->trackingGeometry(), m_geoSvc->getFieldProvider(), acts_logger());
#endif
}

void CKFTracking::process(const Input& input, const Output& output) const {
  process(input, output, m_geoSvc->getActsGeometryContext());
}

void CKFTracking::process(const Input& input, const Output& output,
                     const Acts::GeometryContext& gctx) const {
  process(input, output, &gctx, nullptr);
}

void CKFTracking::process(const Input& input, const Output& output,
                          const Acts::GeometryContext* context, MosaixCkfDiagnostics* audit) const {
  const auto& gctx = context ? *context : m_geoSvc->getActsGeometryContext();
  const auto [init_trk_seeds, meas2Ds]      = input;
  auto [output_track_states, output_tracks] = output;

  if (audit) audit->seedCount = init_trk_seeds->size();
  const bool capture = audit && audit->capture;

  // If measurements or initial track parameters are empty, create empty output containers
  if (meas2Ds->empty() || init_trk_seeds->empty()) {
    debug("No seeds or measurements, creating empty output containers");
    *output_track_states = new Acts::ConstVectorMultiTrajectory();
    *output_tracks       = new Acts::ConstVectorTrackContainer();
    return;
  }

  ActsExamples::TrackParametersContainer acts_init_trk_params;
  ActsExamples::TrackParametersContainer backwardSeeds;
#ifdef MOSAIX_RUN93_FULL_SEARCH
  const auto recovery = MosaixRecovery::configured();
  const bool tryBackward = audit && recovery.backward;
  const bool tryTiles = tryBackward && recovery.extraSeeds && MosaixTileRetry::configured();
#endif
  for (const auto& track_seed : *init_trk_seeds) {

    const auto& track_parameter = track_seed.getParams();

    Acts::BoundVector params;
    params(Acts::eBoundLoc0) =
        track_parameter.getLoc().a * Acts::UnitConstants::mm; // cylinder radius
    params(Acts::eBoundLoc1) =
        track_parameter.getLoc().b * Acts::UnitConstants::mm; // cylinder length
    params(Acts::eBoundPhi)    = track_parameter.getPhi();
    params(Acts::eBoundTheta)  = track_parameter.getTheta();
    params(Acts::eBoundQOverP) = track_parameter.getQOverP() / Acts::UnitConstants::GeV;
    params(Acts::eBoundTime)   = track_parameter.getTime() * Acts::UnitConstants::ns;

#if Acts_VERSION_MAJOR > 45 || (Acts_VERSION_MAJOR == 45 && Acts_VERSION_MINOR >= 1)
    Acts::BoundMatrix cov = Acts::BoundMatrix::Zero();
#else
    Acts::BoundSquareMatrix cov = Acts::BoundSquareMatrix::Zero();
#endif
    for (std::size_t i = 0; const auto& [a, x] : edm4eic_indexed_units) {
      for (std::size_t j = 0; const auto& [b, y] : edm4eic_indexed_units) {
        cov(a, b) = track_parameter.getCovariance()(i, j) * x * y;
        ++j;
      }
      ++i;
    }

    // Construct a perigee surface as the target surface
    auto pSurface = Acts::Surface::makeShared<const Acts::PerigeeSurface>(Acts::Vector3(track_seed.getPerigee().x, track_seed.getPerigee().y, track_seed.getPerigee().z));

    // Create parameters
    const auto particle = m_cfg.electronHypothesis ? Acts::ParticleHypothesis::electron()
                                                  : Acts::ParticleHypothesis::pion();
    acts_init_trk_params.emplace_back(pSurface, params, cov, particle);
#ifdef MOSAIX_RUN93_FULL_SEARCH
    if (tryBackward) {
      // Use the SAME seed line, loose initial uncertainties and physical +X
      // momentum/charge. Only propagation is reversed. No forward fit result
      // enters this independent pass. Reference time is defined at the
      // original upstream perigee, to which both results are extrapolated.
      const auto& initial = acts_init_trk_params.back();
      const Acts::Vector3 start = initial.position(gctx);
      const Acts::Vector3 dir = initial.direction();
      double lastX = start.x();
      for (const auto hit : track_seed.getHits())
        lastX = std::max(lastX, static_cast<double>(hit.getPosition().x));
      const double path = mosaixDownstreamPath(start.x(), lastX, dir.x());
      const Acts::Vector3 end = start + path * dir;
      auto surface = Acts::Surface::makeShared<const Acts::PerigeeSurface>(end);
      auto downstream = params;
      // ACTS natural units: time is a length, c=1.
      downstream(Acts::eBoundTime) += path *
          std::hypot(1., particle.mass() * params(Acts::eBoundQOverP));
      backwardSeeds.emplace_back(surface, downstream, cov, particle);
    }
#endif
  }

  // Each output uses the same reference surface as its input seed.

  // Convert algorithm log level to Acts log level for local logger
  const auto spdlog_level = static_cast<spdlog::level::level_enum>(this->level());
  const auto acts_level   = eicrecon::SpdlogToActsLevel(spdlog_level);
  ACTS_LOCAL_LOGGER(Acts::getDefaultLogger("CKF", acts_level));

  // Get run-scoped contexts from service
  const auto& mctx = m_geoSvc->getActsMagneticFieldContext();
  const auto& cctx = m_geoSvc->getActsCalibrationContext();

  Acts::PropagatorPlainOptions pOptions(gctx, mctx);
  pOptions.maxSteps = 10000;

  EDM4eicMeasurementSourceLinkCalibrator calibratorImpl{meas2Ds};
  Acts::GainMatrixUpdater kfUpdater;
  Acts::MeasurementSelector measSel{m_sourcelinkSelectorCfg};

  Acts::CombinatorialKalmanFilterExtensions<ActsExamples::TrackContainer> extensions;
  extensions.updater.connect<&Acts::GainMatrixUpdater::operator()<
      typename ActsExamples::TrackContainer::TrackStateContainerBackend>>(&kfUpdater);

  ActsExamples::IndexSourceLinkAccessor slAccessor;
  slAccessor.container = &calibratorImpl.orderedSourceLinks();
  using TrackStateCreatorType =
      Acts::TrackStateCreator<ActsExamples::IndexSourceLinkAccessor::Iterator,
                              ActsExamples::TrackContainer>;
  TrackStateCreatorType trackStateCreator;
  trackStateCreator.sourceLinkAccessor
      .template connect<&ActsExamples::IndexSourceLinkAccessor::range>(&slAccessor);
  trackStateCreator.calibrator.template connect<&EDM4eicMeasurementSourceLinkCalibrator::calibrate>(
      &calibratorImpl);
  trackStateCreator.measurementSelector
      .template connect<&Acts::MeasurementSelector::select<Acts::VectorMultiTrajectory>>(&measSel);

  extensions.createTrackStates.template connect<&TrackStateCreatorType::createTrackStates>(
      &trackStateCreator);

  // Set the CombinatorialKalmanFilter options
  CKFTracking::TrackFinderOptions options(gctx, mctx, cctx, extensions, pOptions);

  using Extrapolator        = Acts::Propagator<Acts::EigenStepper<>, Acts::Navigator>;
  using ExtrapolatorOptions = Extrapolator::template Options<
      Acts::ActorList<Acts::MaterialInteractor, Acts::EndOfWorldReached>>;
  Extrapolator extrapolator(Acts::EigenStepper<>(m_BField),
                            Acts::Navigator({.trackingGeometry = m_geoSvc->trackingGeometry()},
                                            acts_logger().cloneWithSuffix("Navigator")),
                            acts_logger().cloneWithSuffix("Propagator"));
  ExtrapolatorOptions extrapolationOptions(gctx, mctx);

  // Create track container
  auto trackContainer      = std::make_shared<Acts::VectorTrackContainer>();
  auto trackStateContainer = std::make_shared<Acts::VectorMultiTrajectory>();
  ActsExamples::TrackContainer acts_tracks(trackContainer, trackStateContainer);

  // Create temporary track container
  auto trackContainerTemp      = std::make_shared<Acts::VectorTrackContainer>();
  auto trackStateContainerTemp = std::make_shared<Acts::VectorMultiTrajectory>();
  ActsExamples::TrackContainer acts_tracks_temp(trackContainerTemp, trackStateContainerTemp);

  // Add seed number column
  acts_tracks.addColumn<unsigned int>("seed");
  acts_tracks_temp.addColumn<unsigned int>("seed");
  Acts::ProxyAccessor<unsigned int> seedNumber("seed");
#ifdef MOSAIX_RUN93_FULL_SEARCH
  // Keep filter/smoothing transport Jacobians in their native order. The
  // direction marker survives the ACTS deep copies and ambiguity solver.
  acts_tracks.addColumn<unsigned int>("mosaixBackward");
  acts_tracks_temp.addColumn<unsigned int>("mosaixBackward");
  Acts::ProxyAccessor<unsigned int> backwardFlag("mosaixBackward");
  acts_tracks.addColumn<unsigned int>("mosaixTileRetry");
  acts_tracks_temp.addColumn<unsigned int>("mosaixTileRetry");
  Acts::ProxyAccessor<unsigned int> tileRetryFlag("mosaixTileRetry");
#endif

  // Run the original seed order to completion before appending reverse
  // branches. Preserve every baseline candidate and its seed index.
  MosaixPassMatches matches;
  auto runPass = [&](const ActsExamples::TrackParametersContainer& starts, bool backward,
                     const CKFTrackingFunction& finder, const MosaixTileRetry* retry = nullptr) {
    options.propagatorPlainOptions.direction = backward ? Acts::Direction::Backward()
                                                       : Acts::Direction::Forward();
    const auto stop = retry ? retry->seed + 1 : starts.size();
    for (std::size_t iseed = retry ? retry->seed : 0; iseed < stop; ++iseed) {
      auto record = [&](const char* status, std::string error = {}) -> MosaixCkfDiagnostics::Attempt* {
        if (!capture) return nullptr;
        audit->attempts.push_back({iseed, backward, status, 0, 0, {}, std::move(error)});
        audit->attempts.back().tileRetry = retry != nullptr;
        return &audit->attempts.back();
      };
      acts_tracks_temp.clear();
      auto result = finder(starts.at(iseed), options, acts_tracks_temp);
      if (!result.ok()) {
        debug("Track finding failed for seed {} with error {}", iseed, result.error().message());
        if (capture) record("finderError", result.error().message());
        continue;
      }
      if (result.value().empty()) record("noCandidate");

      for (auto& track : result.value()) {
        auto* branch = record("accepted");
        if (branch) inspectBranch(track, *branch);
        auto lastMeasurement = Acts::findLastMeasurementState(track);
        if (!lastMeasurement.ok()) {
          if (branch) branch->status = "noMeasurement";
          debug("Track {} for seed {} has no valid measurements, skipping", track.index(), iseed);
          continue;
        }
        if (track.nMeasurements() < m_cfg.numMeasurementsMin) {
          if (branch) branch->status = "tooFewMeasurements";
          trace("Track {} for seed {} has fewer measurements than minimum of {}, skipping",
                track.index(), iseed, m_cfg.numMeasurementsMin);
          continue;
        }
        auto smoothingResult = Acts::smoothTrack(gctx, track, acts_logger());
        if (!smoothingResult.ok()) {
          if (branch) {
            branch->status = "smoothingFailed";
            branch->error = smoothingResult.error().message();
          }
          debug("Smoothing for seed {} and track {} failed with error {}", iseed, track.index(),
                smoothingResult.error().message());
          continue;
        }
        auto extrapolationResult = Acts::extrapolateTrackToReferenceSurface(
            track, acts_init_trk_params.at(iseed).referenceSurface(), extrapolator,
            extrapolationOptions, Acts::TrackExtrapolationStrategy::firstOrLast, acts_logger());
        if (!extrapolationResult.ok()) {
          if (branch) {
            branch->status = "extrapolationFailed";
            branch->error = extrapolationResult.error().message();
          }
          debug("Extrapolation for seed {} and track {} failed with error {}", iseed, track.index(),
                extrapolationResult.error().message());
          continue;
        }

        if (!backwardSeeds.empty()) {
          std::vector<std::size_t> ids, excluded;
          for (const auto state : track.trackStatesReversed()) {
            if (!state.typeFlags().isOutlier() && !state.typeFlags().isMeasurement()) continue;
            if (!state.hasUncalibratedSourceLink())
              throw std::runtime_error("Missing MOSAIX source link in bidirectional fit");
            auto& group = state.typeFlags().isOutlier() ? excluded : ids;
            group.push_back(state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>().index());
          }
          if (ids.size()!=track.nMeasurements() || excluded.size()!=track.nOutliers())
            throw std::runtime_error("Inconsistent MOSAIX measurements in bidirectional fit");
          if (retry && !retry->coveredBy(ids)) {
            if (branch) branch->status = "missingSeedHit";
            continue;
          }
          if (matches.duplicate(std::move(ids), std::move(excluded), backward || retry)) {
            if (branch) branch->status = "duplicate";
            continue;
          }
        }
        seedNumber(track) = iseed;
#ifdef MOSAIX_RUN93_FULL_SEARCH
        backwardFlag(track) = backward ? 1u : 0u;
        tileRetryFlag(track) = retry ? 1u : 0u;
#endif
        auto acts_tracks_proxy = acts_tracks.makeTrack();
        acts_tracks_proxy.copyFrom(track);
      }
    }
  };
  runPass(acts_init_trk_params, false, *m_trackFinderFunc);
  if (!backwardSeeds.empty()) runPass(backwardSeeds, true, *m_trackFinderFunc);
#ifdef MOSAIX_RUN93_FULL_SEARCH
  // Only retry missing paths near a tile boundary after both original passes. Keep the
  // original seed, cuts, covariance, field, reference and ambiguity resolution.
  if (tryTiles) {
    const auto geometry = m_geoSvc->trackingGeometry();
    for (std::size_t i = 0; i < acts_init_trk_params.size(); ++i) {
      auto retry = edgeSeed(i, init_trk_seeds->at(i), acts_init_trk_params.at(i),
                            *meas2Ds, *geometry, gctx, m_cfg.physicalLayers);
      if (!retry || matches.covers(*retry)) continue;
      ++audit->tileRetrySeeds;
      const auto finder = makeMosaixTileRetry(geometry, m_BField, acts_logger(), *retry);
      runPass(acts_init_trk_params, false, *finder, &*retry);
      if (!matches.covers(*retry)) runPass(backwardSeeds, true, *finder, &*retry);
    }
  }
#endif

  // Allocate new const containers and assign pointers to outputs
  *output_track_states = new Acts::ConstVectorMultiTrajectory(std::move(*trackStateContainer));
  *output_tracks       = new Acts::ConstVectorTrackContainer(std::move(*trackContainer));
}

} // namespace eicrecon::telescope
