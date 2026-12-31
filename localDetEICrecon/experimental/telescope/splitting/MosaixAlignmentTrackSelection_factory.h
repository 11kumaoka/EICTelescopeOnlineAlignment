#pragma once

#include "MosaixAlignmentSelection.h"
#include "../alignment/MosaixParameters.h"
#include "MosaixCandidatePaths.h"
#ifdef MOSAIX_RUN93_FULL_SEARCH
#include "../alignment/AlignmentContextFactory.h"
#include "../alignment/MosaixFitReference.h"
#include <services/geometry/acts/ACTSGeo_service.h>
#include <map>
#endif

#include <ActsExamples/EventData/IndexSourceLink.hpp>
#include <ActsExamples/EventData/Track.hpp>
#include <DD4hep/Detector.h>
#include <DD4hep/Readout.h>
#include <DD4hep/IDDescriptor.h>
#include <algorithms/interfaces/WithPodConfig.h>
#include <edm4eic/Measurement2DCollection.h>
#include <edm4eic/TrackerHit.h>
#include <extensions/jana/JOmniFactory.h>
#include <services/geometry/dd4hep/DD4hep_service.h>

#include <memory>
#include <optional>
#include <stdexcept>

namespace eicrecon::telescope {

struct MosaixAlignmentSelectionConfig {
  unsigned requiredLayerMask = mosaix_layers::legacyMask;
};

class MosaixAlignmentTrackSelection_factory
    : public JOmniFactory<MosaixAlignmentTrackSelection_factory, MosaixAlignmentSelectionConfig> {
  Input<Acts::ConstVectorTrackContainer> m_tracks{this};
  Input<Acts::ConstVectorMultiTrajectory> m_states{this};
  PodioInput<edm4eic::Measurement2D> m_measurements{this};
  Input<splitting::MosaixCandidatePaths> m_paths{this};
#ifdef MOSAIX_RUN93_FULL_SEARCH
  Input<::telescope::EventAlignmentContext> m_alignment{this};
  Service<ACTSGeo_service> m_acts{this};
#endif
  ParameterRef<unsigned> m_requiredLayerMask{this, "requiredLayerMask", config().requiredLayerMask,
                                            "Required physical-layer bitmask for alignment tracks"};
  Output<Acts::ConstVectorTrackContainer> m_selectedTracks{this};
  Output<Acts::ConstVectorMultiTrajectory> m_selectedStates{this};
  Output<MosaixAlignmentDecisions> m_decisions{this};
  unsigned m_minLayers = 0;
  bool m_requireEndpoints = false;
  unsigned m_maxOutliers = 0;
  Service<DD4hep_service> m_geometry{this};
  const dd4hep::DDSegmentation::BitFieldCoder* m_decoder = nullptr;

  std::optional<unsigned> layerOf(const ActsExamples::ConstTrackStateProxy& state) {
    if (!state.hasReferenceSurface() || !state.hasUncalibratedSourceLink() ||
        (!state.typeFlags().isOutlier() && (!state.hasSmoothed() || !state.hasCalibrated() ||
         state.calibratedSize() != 2 || !state.smoothed().allFinite())))
      return std::nullopt;
    const auto source = state.getUncalibratedSourceLink();
    const auto* link = source.getPtr<ActsExamples::IndexSourceLink>();
    if (!link || link->index() >= m_measurements()->size() ||
        link->geometryId() != state.referenceSurface().geometryId())
      return std::nullopt;
    const auto measurement = m_measurements()->at(link->index());
    if (measurement.getSurface() != link->geometryId().value() ||
        measurement.getHits().size() != 1)
      return std::nullopt;
    // CKF copies the two local coordinates in mm. Also catch a wrong
    // measurement index on the same surface.
    if (!state.typeFlags().isOutlier()) {
      const auto loc = measurement.getLoc();
      const auto calibrated = state.calibrated<2>();
      if (!calibrated.allFinite() || calibrated[0] != loc.a || calibrated[1] != loc.b)
        return std::nullopt;
    }
    const auto hit = measurement.getHits()[0];
    if (!hit.isAvailable() || hit.getObjectID().index < 0) return std::nullopt;
    return m_decoder->get(hit.getCellID(), "layer");
  }

#ifdef MOSAIX_RUN93_FULL_SEARCH
  template <class Track>
  AlignmentDecision checkDerivatives(const Track& track, MosaixAlignmentDecisions& decisions) {
    // Match MosaixMille::writeTrack: the first measured physical layer is
    // the reference, regardless of the order of states in the trajectory.
    std::map<unsigned, ActsExamples::ConstTrackStateProxy> states;
    for (const auto state : track.trackStatesReversed()) {
      if (state.typeFlags().isOutlier() || !state.typeFlags().isMeasurement()) continue;
      const auto layer = layerOf(state);
      if (!layer || !states.emplace(*layer, state).second)
        throw std::runtime_error("Invalid layer after MOSAIX alignment selection");
    }
    if (states.empty() || m_alignment().size() != 1 || !m_alignment().front())
      throw std::runtime_error("Missing MOSAIX measurement or alignment context");
    const auto geometry = m_acts().actsGeoProvider();
    if (!geometry) throw std::runtime_error("Missing MOSAIX ACTS geometry");
    const auto reference = mosaixFitReference(track, states, m_alignment().front()->geometry, m_requiredLayerMask());
    for (const auto& entry : states) {
      try {
        (void)nativeEquation(*geometry, reference, entry.second.referenceSurface(),
                             m_alignment().front()->geometry);
      } catch (const NonFiniteDerivative& error) {
        decisions.derivativeFailures.push_back({decisions.values.size(), entry.first,
            error.matrix, error.row, error.column, error.kind});
        return AlignmentDecision::NonFiniteDerivative;
      }
    }
    return AlignmentDecision::Accepted;
  }
#endif

public:
  void Configure() {
    // Share the exact same selection policy with the Mille writer.
    auto manager = GetApplication()->GetJParameterManager();
    if (manager->Exists("MosaixSplitting:alignmentConfig")) {
      const auto settings = ::telescope::mosaixSettings(
          manager->GetParameterValue<std::string>("MosaixSplitting:alignmentConfig"));
      m_minLayers = settings.value("min_layers", 0u);
      m_requireEndpoints = settings.value("require_endpoints", false);
      m_maxOutliers = settings.value("max_outliers", 0u);
      if (settings.contains("active_layers") || m_minLayers) {
        unsigned configuredMask = 0;
        for (int i : ::telescope::mosaixActiveLayers(settings)) configuredMask |= 1u << i;
        if (m_requiredLayerMask() != configuredMask)
          throw std::invalid_argument("Alignment tracking mask disagrees with active_layers");
      }
    }
    m_decoder = m_geometry().detector()->readout("MosaixHits").idSpec().decoder();
    if ((m_requiredLayerMask() >> mosaix_layers::configured(manager)) ||
        std::popcount(m_requiredLayerMask()) < 4)
      throw std::invalid_argument("MOSAIX alignment requires at least four valid layers");
  }

  void Process(int32_t, uint64_t) {
    if (m_tracks().size() != 1 || m_states().size() != 1 ||
        !m_tracks().front() || !m_states().front())
      throw std::runtime_error("Expected one resolved MOSAIX ACTS track/state container pair");

    if (m_paths().size() != 1 || !m_paths().front())
      throw std::runtime_error("Missing MOSAIX alignment layer mask");
    const auto actualMask = m_paths().front()->activeLayerMask;
    if (actualMask != m_requiredLayerMask())
      throw std::runtime_error("MOSAIX alignment selection mask differs from MXTF active layer mask");

    const Acts::TrackContainer input(*m_tracks().front(), *m_states().front());
    ActsExamples::TrackContainer selected{std::make_shared<Acts::VectorTrackContainer>(),
                                          std::make_shared<Acts::VectorMultiTrajectory>()};
    selected.ensureDynamicColumns(input);
    auto decisions = std::make_unique<MosaixAlignmentDecisions>();
    for (const auto track : input) {
      auto decision = alignmentDecision(track, [this](const auto& state) {
        return layerOf(state);
      }, m_requiredLayerMask(), m_minLayers, m_requireEndpoints, m_maxOutliers);
#ifdef MOSAIX_RUN93_FULL_SEARCH
      // Reject before copying so the tracking audit and Mille agree on PODIO indices.
      if (decision == AlignmentDecision::Accepted) decision = checkDerivatives(track, *decisions);
#endif
      decisions->values.push_back(decision);
      // As in AmbiguitySolver, copy the full trajectory, including source
      // links into the original PhysicsEvent's measurement collection.
      if (decision == AlignmentDecision::Accepted) selected.makeTrack().copyFrom(track);
    }
    m_selectedTracks().push_back(new Acts::ConstVectorTrackContainer(std::move(selected.container())));
    m_selectedStates().push_back(new Acts::ConstVectorMultiTrajectory(std::move(selected.trackStateContainer())));
    m_decisions().push_back(decisions.release());
  }
};

} // namespace eicrecon::telescope
