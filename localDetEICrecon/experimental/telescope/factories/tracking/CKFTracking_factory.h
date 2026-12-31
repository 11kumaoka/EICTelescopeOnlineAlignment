// Created by Dmitry Romanov
// Subject to the terms in the LICENSE file found in the top-level directory.
//

#pragma once

#include <ActsExamples/EventData/Track.hpp>
#include <JANA/JEvent.h>
#include "../../alignment/AlignmentContextFactory.h"
#include <edm4eic/TrackParametersCollection.h>
#include <edm4eic/TrajectoryCollection.h>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "../../algorithms/tracking/CKFTracking.h"
#ifdef MOSAIX_RUN93_FULL_SEARCH
#include "../../algorithms/tracking/MosaixCkfDiagnostics.h"
#endif
#include "../../algorithms/tracking/CKFTrackingConfig.h"
#include "extensions/jana/JOmniFactory.h"
#include "services/geometry/acts/ACTSGeo_service.h"

namespace eicrecon::telescope {

class CKFTracking_factory : public JOmniFactory<CKFTracking_factory, CKFTrackingConfig> {

private:
  using AlgoT = eicrecon::telescope::CKFTracking;
  std::unique_ptr<AlgoT> m_algo;

  PodioInput<edm4eic::TrackSeed> m_seeds_input{this};
  PodioInput<edm4eic::Measurement2D> m_measurements_input{this};
  Output<Acts::ConstVectorMultiTrajectory> m_acts_trajectories_output{this};
  Output<Acts::ConstVectorTrackContainer> m_acts_tracks_output{this};
#ifdef MOSAIX_RUN93_FULL_SEARCH
  Output<MosaixCkfDiagnostics> m_diagnostics{this};
  bool m_capture = false;
#endif

  ParameterRef<std::vector<double>> m_etaBins{this, "EtaBins", config().etaBins,
                                              "Eta Bins for ACTS CKF tracking reco"};
  ParameterRef<std::vector<double>> m_chi2CutOff{this, "Chi2CutOff", config().chi2CutOff,
                                                 "Chi2 Cut Off for ACTS CKF tracking"};
  ParameterRef<std::vector<std::size_t>> m_numMeasurementsCutOff{
      this, "NumMeasurementsCutOff", config().numMeasurementsCutOff,
      "Number of measurements Cut Off for ACTS CKF tracking"};
  ParameterRef<std::size_t> m_numMeasurementsMin{
      this, "NumMeasurementsMin", config().numMeasurementsMin,
      "Minimum number of measurements for ACTS CKF tracking"};

  ParameterRef<bool> m_electronHypothesis{this, "ElectronHypothesis", config().electronHypothesis,
      "Use the electron hypothesis; false retains the upstream pion default"};

  Service<ACTSGeo_service> m_ACTSGeoSvc{this};
  Input<::telescope::EventAlignmentContext, true> m_alignment{this};

public:
  void Configure() {
#ifdef MOSAIX_RUN93_FULL_SEARCH
    const auto manager = GetApplication()->GetJParameterManager();
    config().physicalLayers = mosaix_layers::configured(manager);
    m_capture = manager->Exists("mosaix_tracking_audit:output") &&
                !manager->GetParameterValue<std::string>("mosaix_tracking_audit:output").empty() &&
                (!manager->Exists("mosaix_tracking_audit:diagnostics") ||
                 manager->GetParameterValue<std::string>("mosaix_tracking_audit:diagnostics") != "summary");
#endif
    m_algo = std::make_unique<AlgoT>(this->GetPrefix());
    m_algo->level(static_cast<algorithms::LogLevel>(logger()->level()));
    m_algo->applyConfig(config());
    m_algo->init();
  }

  void Process(int32_t /* run_number */, uint64_t /* event_number */) {
    const AlgoT::Input input{m_seeds_input(), m_measurements_input()};
    const AlgoT::Output output{&m_acts_trajectories_output().emplace_back(),
                              &m_acts_tracks_output().emplace_back()};
#ifdef MOSAIX_RUN93_FULL_SEARCH
    auto diagnostics = std::make_unique<MosaixCkfDiagnostics>();
    // The diagnostics object also enables backward and tile recovery. Keep
    // passing it in summary mode and suppress only branch inspection.
    diagnostics->capture = m_capture;
    m_algo->process(input, output, m_alignment().empty() ? nullptr : &m_alignment().front()->geometry,
                    diagnostics.get());
    m_diagnostics().push_back(diagnostics.release());
#else
    if (m_alignment().empty()) {
      m_algo->process(input, output);
    } else {
      m_algo->process(input, output, m_alignment().front()->geometry);
    }
#endif
  }
};

} // namespace eicrecon::telescope
