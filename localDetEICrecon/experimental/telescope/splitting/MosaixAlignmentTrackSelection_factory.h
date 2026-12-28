#pragma once

#include "MosaixAlignmentSelection.h"
#include "../alignment/MosaixParameters.h"
#include "MosaixCandidatePaths.h"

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
  unsigned requiredLayerMask = 0x3f;
};

class MosaixAlignmentTrackSelection_factory
    : public JOmniFactory<MosaixAlignmentTrackSelection_factory, MosaixAlignmentSelectionConfig> {
  Input<Acts::ConstVectorTrackContainer> m_tracks{this};
  Input<Acts::ConstVectorMultiTrajectory> m_states{this};
  PodioInput<edm4eic::Measurement2D> m_measurements{this};
  Input<splitting::MosaixCandidatePaths> m_paths{this};
  ParameterRef<unsigned> m_requiredLayerMask{this, "requiredLayerMask", config().requiredLayerMask,
                                            "Required physical-layer bitmask for alignment tracks"};
  Output<Acts::ConstVectorTrackContainer> m_selectedTracks{this};
  Output<Acts::ConstVectorMultiTrajectory> m_selectedStates{this};
  Output<MosaixAlignmentDecisions> m_decisions{this};
  unsigned m_minLayers = 0;
  bool m_requireEndpoints = false;
  Service<DD4hep_service> m_geometry{this};
  const dd4hep::DDSegmentation::BitFieldCoder* m_decoder = nullptr;

  std::optional<unsigned> layerOf(const ActsExamples::ConstTrackStateProxy& state) {
    if (!state.hasSmoothed() || !state.hasReferenceSurface() ||
        !state.hasUncalibratedSourceLink() || !state.hasCalibrated() ||
        state.calibratedSize() != 2 || !state.smoothed().allFinite())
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
    const auto loc = measurement.getLoc();
    const auto calibrated = state.calibrated<2>();
    if (!calibrated.allFinite() || calibrated[0] != loc.a || calibrated[1] != loc.b)
      return std::nullopt;
    const auto hit = measurement.getHits()[0];
    if (!hit.isAvailable() || hit.getObjectID().index < 0) return std::nullopt;
    return m_decoder->get(hit.getCellID(), "layer");
  }

public:
  void Configure() {
    // Share the exact same selection policy with the Mille writer.
    auto manager = GetApplication()->GetJParameterManager();
    if (manager->Exists("MosaixSplitting:alignmentConfig")) {
      const auto settings = ::telescope::mosaixSettings(
          manager->GetParameterValue<std::string>("MosaixSplitting:alignmentConfig"));
      m_minLayers = settings.value("min_layers", 0u);
      m_requireEndpoints = settings.value("require_endpoints", false);
      if (m_minLayers && m_requiredLayerMask() != 0x3f)
        throw std::invalid_argument("Five-of-six alignment requires six tracking layers");
    }
    m_decoder = m_geometry().detector()->readout("MosaixHits").idSpec().decoder();
    if (m_requiredLayerMask() > 0x3f || std::bitset<6>(m_requiredLayerMask()).count() < 4)
      throw std::invalid_argument("MOSAIX alignment requires at least four valid layers");
  }

  void Process(int32_t, uint64_t) {
    if (m_tracks().size() != 1 || m_states().size() != 1 ||
        !m_tracks().front() || !m_states().front())
      throw std::runtime_error("Expected one resolved MOSAIX ACTS track/state container pair");

    if (m_paths().size() != 1 || !m_paths().front())
      throw std::runtime_error("Missing MOSAIX alignment layer mask");
    const auto actualMask = m_paths().front()->activeLayerMask;
    if ((m_minLayers || m_requiredLayerMask() != 0x3f) && actualMask != m_requiredLayerMask())
      throw std::runtime_error("MOSAIX alignment selection mask differs from MXTF active layer mask");

    const Acts::TrackContainer input(*m_tracks().front(), *m_states().front());
    ActsExamples::TrackContainer selected{std::make_shared<Acts::VectorTrackContainer>(),
                                          std::make_shared<Acts::VectorMultiTrajectory>()};
    selected.ensureDynamicColumns(input);
    auto decisions = std::make_unique<MosaixAlignmentDecisions>();
    for (const auto track : input) {
      const auto decision = alignmentDecision(track, [this](const auto& state) {
        return layerOf(state);
      }, m_requiredLayerMask(), m_minLayers, m_requireEndpoints);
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
