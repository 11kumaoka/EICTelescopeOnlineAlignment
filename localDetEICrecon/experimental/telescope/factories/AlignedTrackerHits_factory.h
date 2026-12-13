#pragma once

#include "../alignment/AlignmentContextFactory.h"

#include <algorithms/geo.h>
#include <algorithms/interfaces/WithPodConfig.h>
#include <algorithms/tracking/ActsGeometryProvider.h>
#include <DDRec/CellIDPositionConverter.h>
#include <Evaluator/DD4hepUnits.h>
#include <edm4eic/TrackerHitCollection.h>
#include <extensions/jana/JOmniFactory.h>
#include <services/geometry/acts/ACTSGeo_service.h>

namespace eicrecon::telescope {

class AlignedTrackerHits_factory : public JOmniFactory<AlignedTrackerHits_factory, NoConfig> {
  PodioInput<edm4eic::TrackerHit> m_nominal{this};
  Input<::telescope::EventAlignmentContext> m_alignment{this};
  PodioOutput<edm4eic::TrackerHit> m_hits{this};
  Service<ACTSGeo_service> m_acts{this};

public:
  void Configure() {}
  void Process(int32_t, uint64_t) {
    const auto& context = m_alignment().at(0)->geometry;
    const auto provider = m_acts().actsGeoProvider();
    const auto& nominal = provider->getActsGeometryContext();
    const auto converter = algorithms::GeoSvc::instance().cellIDPositionConverter();
    for (const auto& hit : *m_nominal()) {
      const auto* volume = converter->findContext(hit.getCellID());
      if (!volume) {
        throw std::runtime_error("SVT hit has no DD4hep volume");
      }
      const auto* surface = provider->surfaceMap().at(volume->identifier);
      const auto center = converter->position(hit.getCellID());
      const Acts::Vector3 point{center.x() / dd4hep::mm, center.y() / dd4hep::mm,
                                center.z() / dd4hep::mm};
      const Acts::Vector3 aligned = surface->localToGlobalTransform(context) *
                                   (surface->localToGlobalTransform(nominal).inverse() * point);
      auto output = hit.clone();
      output.setPosition({static_cast<float>(aligned.x()), static_cast<float>(aligned.y()),
                          static_cast<float>(aligned.z())});
      m_hits()->push_back(output);
    }
  }
};

} // namespace eicrecon::telescope
