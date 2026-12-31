#include "TrackMonitoring.h"
#include "../alignment/AlignmentContextFactory.h"
#include "MosaixTimeframeInfo.h"

#include <Acts/Definitions/Units.hpp>
#include <Acts/EventData/VectorMultiTrajectory.hpp>
#include <Acts/EventData/VectorTrackContainer.hpp>
#include <ActsExamples/EventData/IndexSourceLink.hpp>
#include <ActsExamples/EventData/Track.hpp>
#include <JANA/JApplication.h>
#include <JANA/JEventProcessor.h>
#include <algorithms/tracking/ActsGeometryProvider.h>
#include <services/geometry/acts/ACTSGeo_service.h>
#include <edm4eic/Measurement2DCollection.h>
#include <edm4eic/TrackerHitCollection.h>
#include <cmath>

namespace mosaix::monitoring {
namespace {

struct Axis {
  int bins;
  double min, max;
  void configure(JApplication* app, const std::string& key) {
    const auto prefix = "MosaixMonitoring:" + key;
    app->SetDefaultParameter(prefix + "Bins", bins, "Number of bins");
    app->SetDefaultParameter(prefix + "Min", min, "Lower bound");
    app->SetDefaultParameter(prefix + "Max", max, "Upper bound");
    if (bins < 1 || !std::isfinite(min) || !std::isfinite(max) || min >= max)
      throw std::invalid_argument("Invalid axis for " + prefix);
  }
  auto book(const std::string& name, const std::string& title) const {
    TDirectory::TContext context(nullptr);
    auto h = std::make_unique<TH1D>(name.c_str(), title.c_str(), bins, min, max);
    h->SetDirectory(nullptr);
    return h;
  }
};

struct Residual {
  unsigned layer;
  double x, y;
};
struct Fit {
  double chi2;
  int ndf;
  std::vector<Residual> residuals;
};

class TrackMonitor final : public JEventProcessor {
  std::shared_ptr<MonitoringState> data;

public:
  explicit TrackMonitor(std::shared_ptr<MonitoringState> state) : data(std::move(state)) {
    SetLevel(JEventLevel::PhysicsEvent);
    SetTypeName("MosaixTrackMonitoring");
  }

  void Process(const std::shared_ptr<const JEvent>& event) override {
    using Service = telescope::GeometryAlignmentService;
    const auto& parent = event->GetParent(JEventLevel::Timeslice);
    const auto mask = parent.GetSingle<eic::telescope::streaming::MosaixTimeframeInfo>()->activeLayerMask;
    const auto assignments = parent.Get<Service::Assignment>(telescope::kMosaixAlignmentAssignment, false);
    const auto contexts = event->Get<telescope::EventAlignmentContext>("TelescopeAlignment", false);
    if (contexts.size() != assignments.size() || contexts.size() > 1)
      throw std::runtime_error("MOSAIX parent and track alignment assignments differ");
    const auto provider = GetApplication()->GetService<ACTSGeo_service>()->actsGeoProvider();
    const auto& geometry = contexts.empty() ? provider->getActsGeometryContext() : contexts.front()->geometry;
    std::string version = "unassigned";
    if (!contexts.empty()) {
      const auto* snapshot = geometry.maybeGet<Service::SnapshotPtr>();
      if (!snapshot || !*snapshot || *snapshot != assignments.front()->snapshot ||
          contexts.front()->sequence != assignments.front()->sequence ||
          contexts.front()->version != (*snapshot)->version)
        throw std::runtime_error("MOSAIX track alignment snapshot mismatch");
      version = std::to_string(contexts.front()->version);
    }

    // Alias the event-owned const containers for this callback only.
    const auto* tracks = event->GetSingle<Acts::ConstVectorTrackContainer>("MosaixResolvedActsTracks");
    const auto* states = event->GetSingle<Acts::ConstVectorMultiTrajectory>("MosaixResolvedActsStates");
    const Acts::TrackContainer<Acts::ConstVectorTrackContainer, Acts::ConstVectorMultiTrajectory,
                               Acts::ConstRefHolder> container(*tracks, *states);
    const auto* measurements = event->GetCollection<edm4eic::Measurement2D>("MosaixMeasurements");
    const auto* hits = event->GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
    std::vector<Fit> fits;
    for (const auto track : container) {
      Fit fit{track.chi2(), static_cast<int>(track.nDoF()), {}};
      for (const auto state : track.trackStatesReversed()) {
        if (!state.typeFlags().isMeasurement()) continue;
        if (!state.hasSmoothed() || !state.hasUncalibratedSourceLink() || state.calibratedSize() != 2)
          throw std::runtime_error("Incomplete MOSAIX ACTS measurement state");
        const auto link = state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>();
        const auto measurement = measurements->at(link.index());
        const auto& surface = state.referenceSurface();
        if (measurement.getHits().size() != 1 || link.geometryId() != surface.geometryId() ||
            measurement.getSurface() != surface.geometryId().value())
          throw std::runtime_error("Inconsistent MOSAIX measurement surface or relation");
        const auto id = measurement.getHits()[0].getObjectID();
        if (id.index < 0 || hits->at(id.index).getObjectID() != id)
          throw std::runtime_error("Invalid MOSAIX track hit");
        const auto hit = hits->at(id.index);
        const auto layer = static_cast<unsigned>((hit.getCellID() >> 11) & 0x3f);
        if (layer >= data->x.size() || !(mask & (1u << layer)))
          throw std::runtime_error("Invalid MOSAIX track layer");

        // The fitted state includes this measurement. Project the bound
        // position through its aligned surface before comparing global Y/Z.
        const Acts::BoundTrackParameters smoothed(surface.getSharedPtr(), state.smoothed(),
                                                   state.smoothedCovariance(), track.particleHypothesis());
        const auto prediction = smoothed.position(geometry);
        const auto p = hit.getPosition();
        constexpr auto um = Acts::UnitConstants::um;
        fit.residuals.push_back({layer, (p.y - prediction.y()) / um, (p.z - prediction.z()) / um});
      }
      if (fit.residuals.size() != track.nMeasurements())
        throw std::runtime_error("Inconsistent MOSAIX measurement count");
      fits.push_back(std::move(fit));
    }

    std::lock_guard lock(data->mutex);
    data->checkMask(mask);
    auto& pending = data->pending[{parent.GetRunNumber(), parent.GetEventNumber()}];
    if (!pending.children.insert(event->GetEventNumber()).second)
      throw std::runtime_error("Duplicate MOSAIX child in track monitoring");
    pending.tracks += fits.size();
    auto& groups = (*data->totals.tracks)[std::to_string(event->GetRunNumber())];
    auto& stats = groups.try_emplace(version, data->x.size()).first->second;
    ++stats.events;
    data->multiplicity->Fill(fits.size());
    for (const auto& fit : fits) {
      stats.addFit(fit.chi2, fit.ndf);
      data->chi2->Fill(fit.chi2);
      data->ndf->Fill(fit.ndf);
      if (fit.ndf > 0) data->ratio->Fill(fit.chi2 / fit.ndf);
      data->measurements->Fill(fit.residuals.size());
      for (const auto& r : fit.residuals) {
        data->x[r.layer]->Fill(r.x);
        data->y[r.layer]->Fill(r.y);
        stats.residual_x_um[r.layer].add(r.x);
        stats.residual_y_um[r.layer].add(r.y);
      }
    }
    ++data->totals.revision;
  }
};
} // namespace

void configureTracks(JApplication* app, const std::shared_ptr<MonitoringState>& data) {
  bool enabled = false;
  app->SetDefaultParameter("MosaixMonitoring:trackEnabled", enabled, "Monitor resolved MOSAIX ACTS tracks");
  if (!enabled) return;
  auto& window = data->totals.timeframeTracks.window;
  app->SetDefaultParameter("MosaixMonitoring:meanTracksWindow", window,
                           "Trailing number of parent timeframes per run");
  if (window < 1) throw std::runtime_error("MosaixMonitoring:meanTracksWindow must be positive");
  Axis residualX{400, -100, 100}, residualY{400, -100, 100};
  Axis chi2{200, 0, 100}, ratio{200, 0, 10}, ndf{31, -0.5, 30.5};
  Axis measurements{11, -0.5, 10.5}, multiplicity{21, -0.5, 20.5};
  residualX.configure(app, "residualX");
  residualY.configure(app, "residualY");
  chi2.configure(app, "trackChi2");
  ratio.configure(app, "trackChi2Ndf");
  ndf.configure(app, "trackNdf");
  measurements.configure(app, "trackMeasurements");
  multiplicity.configure(app, "tracksPerEvent");
  for (unsigned i = 0; i < data->x.size(); ++i) {
    const auto layer = std::to_string(i);
    data->x[i] = residualX.book("residual_x_l" + layer, "Layer " + layer + ";Biased X residual [#mum];Measurements");
    data->y[i] = residualY.book("residual_y_l" + layer, "Layer " + layer + ";Biased Y residual [#mum];Measurements");
  }
  data->chi2 = chi2.book("track_chi2", "Resolved tracks;#chi^{2};Tracks");
  data->ratio = ratio.book("track_chi2_ndf", "Resolved tracks;#chi^{2}/NDF;Tracks");
  data->ndf = ndf.book("track_ndf", "Resolved tracks;ACTS NDF;Tracks");
  data->measurements = measurements.book("track_measurements", "Resolved tracks;Measurements;Tracks");
  data->multiplicity = multiplicity.book("tracks_per_event", "Resolved tracks;Tracks;PhysicsEvents");
  data->totals.tracks.emplace();
  app->Add(new TrackMonitor(data));
}

} // namespace mosaix::monitoring
