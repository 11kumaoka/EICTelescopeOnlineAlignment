// SPDX-License-Identifier: LGPL-3.0-or-later
// Adapted from EICrecon ActsToTracks_factory (Copyright 2024, Dmitry Kalinkin).
#pragma once

#include "../alignment/AlignmentContextFactory.h"
#include <algorithms/tracking/ActsToTracks.h>
#include <edm4eic/EDM4eicVersion.h>
#include <extensions/jana/JOmniFactory.h>
#include <Acts/Definitions/Units.hpp>
#include <cmath>
#include <ActsExamples/EventData/Track.hpp>

namespace eicrecon::telescope {
class MosaixActsToTracks_factory : public JOmniFactory<MosaixActsToTracks_factory, NoConfig> {
  std::unique_ptr<ActsToTracks> m_algo;
  PodioInput<edm4eic::Measurement2D> m_measurements{this};
  PodioInput<edm4eic::TrackSeed> m_seeds{this};
  Input<Acts::ConstVectorMultiTrajectory> m_states{this};
  Input<Acts::ConstVectorTrackContainer> m_tracks{this};
  Input<::telescope::EventAlignmentContext, true> m_alignment{this};
  PodioOutput<edm4eic::Trajectory> m_trajectories{this};
  PodioOutput<edm4eic::TrackParameters> m_parameters{this};
  PodioOutput<edm4eic::Track> m_output{this};
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
  PodioOutput<edm4eic::MCRecoTrackParticleLink> m_links{this};
#endif

public:
  void Configure() {
    m_algo = std::make_unique<ActsToTracks>(GetPrefix());
    m_algo->level(static_cast<algorithms::LogLevel>(logger()->level()));
    m_algo->applyConfig(config());
    m_algo->init();
  }

  void Process(int32_t, uint64_t) {
    // MXTF carries no particle truth. Keep the standard algorithm's association
    // inputs empty and never infer associations from a pixel address.
    edm4eic::MCRecoTrackerHitAssociationCollection rawAssociations;
    edm4eic::MCRecoTrackParticleAssociationCollection associations;
    if (m_states().size() != 1 || m_tracks().size() != 1 || !m_states().front() || !m_tracks().front())
      throw std::runtime_error("Expected one resolved MOSAIX ACTS container and state store");
    const auto* states = m_states().at(0);
    const auto* tracks = m_tracks().at(0);
    m_algo->process({m_measurements(), m_seeds(), states, tracks, &rawAssociations},
                    {m_trajectories().get(), m_parameters().get(), m_output().get(),
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
                     m_links().get(),
#endif
                     &associations});

    if (associations.size() != 0
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
        || m_links()->size() != 0
#endif
    ) throw std::runtime_error("Unexpected MC association for MOSAIX data");

    // ActsToTracks has no event context argument. Evaluate the reference
    // position with the CKF snapshot and retain the resolved ACTS fit statistics.
    ActsExamples::ConstTrackContainer resolved(
        std::make_shared<Acts::ConstVectorTrackContainer>(*tracks),
        std::make_shared<Acts::ConstVectorMultiTrajectory>(*states));
    if (resolved.size() != m_output()->size())
      throw std::runtime_error("MOSAIX resolved track conversion lost tracks");
    const auto geometry = m_alignment().empty() ? Acts::GeometryContext::dangerouslyDefaultConstruct()
                                                 : m_alignment().front()->geometry;
    size_t index = 0;
    for (const auto track : resolved) {
      const auto p = track.createParametersAtReference().position(geometry);
      auto parameters = m_parameters()->at(index);
      auto output = m_output()->at(index++);
      // In the pinned release the time covariance is already in ns^2, but
      // both central values and Track.timeError are still in ACTS units.
      const float timeNS = track.parameters()[Acts::eBoundTime] / Acts::UnitConstants::ns;
      parameters.setTime(timeNS);
      output.setTime(timeNS);
      output.setTimeError(std::sqrt(parameters.getCovariance()(5, 5)));
      output.setPosition({float(p.x()), float(p.y()), float(p.z())});
      output.setChi2(track.chi2());
      output.setNdf(track.nDoF());
    }
  }
};
} // namespace eicrecon::telescope
