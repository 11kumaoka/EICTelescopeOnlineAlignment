#pragma once

#include "MosaixCandidatePaths.h"
#include "MosaixRecovery.h"
#include <bit>

#include <edm4eic/TrackParametersCollection.h>
#include <edm4eic/TrackSeedCollection.h>
#include <edm4eic/TrackerHitCollection.h>
#include <extensions/jana/JOmniFactory.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <map>
#include <stdexcept>
#include <vector>

namespace eicrecon::telescope::splitting {

struct MosaixSeedConfig {
  float beamQOverP = -1.f;
};

class MosaixSeed_factory : public JOmniFactory<MosaixSeed_factory, MosaixSeedConfig> {
  using HitGroup = std::map<unsigned, edm4eic::TrackerHit>;

  PodioInput<edm4eic::TrackerHit> m_trackerHits_inCol{this};
  Input<MosaixCandidatePaths> m_candidatePaths{this};
  PodioOutput<edm4eic::TrackSeed> m_seeds_outCol{this};
  PodioOutput<edm4eic::TrackParameters> m_parameters_outCol{this};
  ParameterRef<float> m_beamQOverP{this, "beamQOverP", config().beamQOverP,
                                    "Signed beam momentum prior (1/GeV)"};

  void makeSeed(const HitGroup& hits) {
    // Fit a straight line in global Y and Z as a function of global X.
    std::array<double, 3> mean{};
    for (const auto& [layer, hit] : hits) {
      const auto p = hit.getPosition();
      mean[0] += p.x;
      mean[1] += p.y;
      mean[2] += p.z;
    }
    for (auto& coordinate : mean) coordinate /= hits.size();

    double xx = 0., xy = 0., xz = 0.;
    for (const auto& [layer, hit] : hits) {
      const auto p = hit.getPosition();
      const double dx = p.x - mean[0];
      xx += dx * dx;
      xy += dx * (p.y - mean[1]);
      xz += dx * (p.z - mean[2]);
    }
    if (xx <= 0.) throw std::runtime_error("MOSAIX seed has zero beam-axis span");

    const double dy = xy / xx;
    const double dz = xz / xx;
    const auto first = hits.begin()->second.getPosition();
    const double x = first.x - 1.; // Start upstream of the first contributing plane.
    const double y = mean[1] + (x - mean[0]) * dy;
    const double z = mean[2] + (x - mean[0]) * dz;

    auto parameter = m_parameters_outCol()->create();
    parameter.setType(-1);
    parameter.setLoc({0.f, 0.f});
    parameter.setPhi(static_cast<float>(std::atan2(dy, 1.)));
    parameter.setTheta(static_cast<float>(std::atan2(std::hypot(1., dy), dz)));
    parameter.setQOverP(m_beamQOverP());
    // Window time was used for event identification. The seed's ACTS time
    // coordinate starts at zero; no particle arrival time was measured.
    parameter.setTime(0.f);
    edm4eic::Cov6f covariance{};
    constexpr std::array diagonal{1.f, 1.f, 1.e-3f, 1.e-3f, 1.e-4f, 1.f};
    for (unsigned i = 0; i < diagonal.size(); ++i) covariance(i, i) = diagonal[i];
    parameter.setCovariance(covariance);

    auto seed = m_seeds_outCol()->create();
    seed.setPerigee({static_cast<float>(x), static_cast<float>(y), static_cast<float>(z)});
    seed.setParams(parameter);
    for (const auto& [layer, hit] : hits) seed.addToHits(hit);
  }

public:
  void Configure() {
    if (!std::isfinite(m_beamQOverP()) || m_beamQOverP() == 0.f)
      throw std::invalid_argument("MOSAIX beamQOverP must be finite and nonzero");
  }

  void Process(int32_t, uint64_t) {
    const auto* hits = m_trackerHits_inCol();
    const auto& paths = *m_candidatePaths().at(0);
    if (paths.layers.size() != hits->size()) throw std::runtime_error("MOSAIX seed provenance mismatch");

    // Distinct directional paths can share hits. Seed an identical path
    // only once, even when it occurs in several forward/backward matches.
    auto emit = [&](const std::vector<size_t>& path) {
      HitGroup group;
      for (const auto i : path) {
        const auto layer = paths.layers.at(i);
        if (layer >= mosaix_layers::maxCount || !(paths.activeLayerMask & (1u << layer)) ||
            !group.emplace(layer, hits->at(i)).second)
          throw std::runtime_error("MOSAIX seed path repeats a layer or has an invalid layer");
      }
      if (group.size() < 3) throw std::runtime_error("MOSAIX seed path has fewer than three layers");
      makeSeed(group);
    };
    if (!paths.seedSearch) {
      emit(paths.forward);
      if (paths.backward!=paths.forward) emit(paths.backward);
      return;
    }

    // The parent already fixed the time region using precise window times.
    // Run the spatial search only inside this child, without imposing the
    // legacy time cut again. A time coincidence may produce no seeds.
    std::vector<TrackCandidateFinder::Hit> points;
    for (size_t i = 0; i < hits->size(); ++i) {
      const auto hit = hits->at(i);
      const auto p = hit.getPosition();
      const double start = hit.getTime();
      points.push_back({i, paths.layers[i], p.x, p.y, p.z, start, start + hit.getTimeError()});
    }
    auto search = *paths.seedSearch;
    bool recover = false;
#ifdef MOSAIX_RUN93_FULL_SEARCH
    search.trackingLayers = std::popcount(paths.activeLayerMask);
    if (search.trackingLayers >= 4) {
      const auto recovery = MosaixRecovery::configured();
      recover = recovery.extraSeeds;
      search.shortSeeds = recovery.shortSeeds;
    }
#endif
    for (const auto& path : TrackCandidateFinder::seedPaths(points, search, recover))
      emit(path);
  }
};

} // namespace eicrecon::telescope::splitting
