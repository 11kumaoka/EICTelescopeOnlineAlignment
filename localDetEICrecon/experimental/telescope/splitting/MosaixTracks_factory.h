// SPDX-License-Identifier: LGPL-3.0-or-later
#pragma once

#include <algorithms/tracking/ActsToTracks.h>
#include <extensions/jana/JOmniFactory.h>

namespace eicrecon::telescope {

// The installed ActsToTracks_factory requires an MC association input.
// Use its algorithm directly with private, empty association buffers.
class MosaixTracks_factory : public JOmniFactory<MosaixTracks_factory, NoConfig> {
  PodioInput<edm4eic::Measurement2D> measurements{this};
  PodioInput<edm4eic::TrackSeed> seeds{this};
  Input<Acts::ConstVectorMultiTrajectory> states{this};
  Input<Acts::ConstVectorTrackContainer> tracks{this};
  PodioOutput<edm4eic::Trajectory> trajectories{this};
  PodioOutput<edm4eic::TrackParameters> parameters{this};
  PodioOutput<edm4eic::Track> fitted{this};
  std::unique_ptr<ActsToTracks> converter;

public:
  void Configure() {
    converter = std::make_unique<ActsToTracks>(GetPrefix());
    converter->level(static_cast<algorithms::LogLevel>(logger()->level()));
    converter->applyConfig(config());
    converter->init();
  }

  void Process(int32_t, uint64_t) {
    if (states().size() != 1 || tracks().size() != 1 || !states().front() || !tracks().front())
      throw std::runtime_error("Expected one resolved MOSAIX ACTS container and state store");
    // The pinned implementation dereferences nominally optional ports.
    // No truth objects or relations are supplied or published.
    edm4eic::MCRecoTrackerHitAssociationCollection empty;
    edm4eic::MCRecoTrackParticleAssociationCollection associations;
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
    edm4eic::MCRecoTrackParticleLinkCollection links;
#endif
    converter->process({measurements(), seeds(), states().front(), tracks().front(), &empty},
                       {trajectories().get(), parameters().get(), fitted().get(),
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
                        &links,
#endif
                        &associations});
    if (associations.size() != 0
#if EDM4EIC_BUILD_VERSION >= EDM4EIC_VERSION(8, 7, 0)
        || links.size() != 0
#endif
    ) throw std::runtime_error("Unexpected MC association for MOSAIX data");
  }
};
} // namespace eicrecon::telescope
