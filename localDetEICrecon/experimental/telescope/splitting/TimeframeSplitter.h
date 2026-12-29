#pragma once

#include "TrackCandidateFinder.h"
#include "MosaixClusterLinks.h"

#include <JANA/Components/JComponent.h>
#include <JANA/Components/JPodioOutput.h>
#include <JANA/JEventUnfolder.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4eic/TrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include "../alignment/MosaixTrackSet.h"
#include <optional>
#include <cstdint>
#include <vector>
#include <string>

namespace eicrecon::telescope::splitting {

// Mirrors EICrecon src/global/splitting/TimeframeSplitter.{h,cc}:
// Timeslice -> PhysicsEvent, ConfigT/ParameterRef, _inCol/_outCol,
// child_idx==0 initial scan, and JEventUnfolder::Result.
struct TimeframeSplitter : public JEventUnfolder {
  struct ConfigT : public TrackCandidateFinder::ConfigT {
    std::string eventIdentification = "time";
    bool includeLateHits = false;
    bool includeIncompleteWindows = false;
    unsigned trackingLayerMask = 0; // Zero inherits the parent's readout mask.
  };

  TimeframeSplitter();
  ConfigT& config() { return m_config; }
  Result Unfold(const JEvent& parent, JEvent& child, int child_idx) override;

private:
  ConfigT m_config;
  ParameterRef<std::string> m_eventIdentification{
      this, "event_identification", m_config.eventIdentification,
      "Build one child per time peak (time) or per track candidate (track)"};
  ParameterRef<double> m_searchTimeNs{
      this, "search_time_ns", m_config.searchTimeNs, "Inclusive time search half-width in ns"};
  ParameterRef<size_t> m_minCoincidentLayers{
      this, "min_coincident_layers", m_config.minCoincidentLayers, "Layers required for timing alone"};
  ParameterRef<size_t> m_recoveryMinLayers{
      this, "recovery_min_layers", m_config.recoveryMinLayers, "Minimum layers for Z recovery"};
  ParameterRef<double> m_recoveryMaxResidualZ{
      this, "recovery_max_residual_z_mm", m_config.recoveryMaxResidualZ,
      "Maximum Z deviation from the line between outer hits (mm)"};
  ParameterRef<unsigned> m_trackingLayerMask{
      this, "tracking_layer_mask", m_config.trackingLayerMask,
      "Subset of readout layers for PhysicsEvents and alignment (0 inherits readout)"};
  std::string m_auditPath;
  ParameterRef<std::string> m_parentAudit{
      this, "parent_audit", m_auditPath, "Optional parent audit JSONL before child emission"};
  std::string m_setProvenancePath;
  ParameterRef<std::string> m_setProvenance{
      this, "set_provenance", m_setProvenancePath, "Frozen track set metadata for final PODIO output"};
  std::optional<MosaixSetProvenance> m_setMetadata;
  ParameterRef<double> m_timeResolution_MOSAIX{
      this, "timeResolution_MOSAIX", m_config.timeResolution_MOSAIX,
      "Fallback window width (ns) only for explicitly enabled open windows"};
  ParameterRef<size_t> m_searchWindowRange{
      this, "search_window_range", m_config.searchWindowRange, "Neighboring window range"};
  ParameterRef<size_t> m_minTrackHits{
      this, "min_track_hits", m_config.minTrackHits, "Minimum distinct layers per track candidate"};
  ParameterRef<size_t> m_minCommonHits{
      this, "min_common_hits", m_config.minCommonHits, "Minimum common hits in distinct layers"};
  ParameterRef<double> m_maxInitialSlope{
      this, "max_initial_slope", m_config.maxInitialSlope, "Maximum initial transverse slope"};
  ParameterRef<double> m_maxResidual{
      this, "max_residual", m_config.maxResidual, "Maximum spatial residual in mm"};
  ParameterRef<double> m_preferredSeedResidual{
      this, "preferred_seed_residual_mm", m_config.preferredSeedResidual,
      "Optional narrower first seed search in mm for time-selected children (zero disables)"};
  ParameterRef<bool> m_includeLateHits{
      this, "include_late_hits", m_config.includeLateHits, "Include flagged late hits"};
  ParameterRef<bool> m_includeIncompleteWindows{
      this, "include_incomplete_windows", m_config.includeIncompleteWindows,
      "Include flagged incomplete windows"};

  PodioInput<edm4hep::EventHeader> m_eventHeader_inCol{this, {.name="EventHeader"}};
  PodioInput<edm4eic::RawTrackerHit> m_rawTrackerHits_inCol{this, {.name="MosaixRawHits"}};
  PodioInput<edm4eic::TrackerHit> m_trackerHits_inCol{this, {.name="MosaixRecHits"}};

  PodioOutput<edm4hep::EventHeader> m_eventHeader_outCol{this,"EventHeader"};
  PodioOutput<edm4eic::RawTrackerHit> m_rawTrackerHits_outCol{this,"MosaixRawHits"};
  PodioOutput<edm4eic::TrackerHit> m_trackerHits_outCol{this,"MosaixRecHits"};

  TrackCandidateFinder::PhysicsEventMap m_physicsEventMap;
  std::vector<size_t> m_rawHitIndices;
  const MosaixClusterLinks* m_links = nullptr; // Owned by the current parent.
  uint64_t m_NewEventCount = 0;

  void buildPhysicsEventMap(const JEvent& parent);
};

} // namespace eicrecon::telescope::splitting
