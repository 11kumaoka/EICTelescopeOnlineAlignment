#include "MosaixTimeframeSelection.h"
#include "../monitoring/RunStatistics.h"
#include "TimeframeSplitter.h"
#include "MosaixCandidatePaths.h"
#include "MosaixParentHitView.h"
#include "MosaixTimeframeInfo.h"
#include "../alignment/AlignmentContextFactory.h"

#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <JANA/Utils/JTypeInfo.h>
#include <nlohmann/json.hpp>
#include <podio/Frame.h>
#include <algorithm>
#include <cmath>
#include <fstream>
#include <limits>
#include <memory>
#include <stdexcept>

namespace eicrecon::telescope::splitting {
namespace {
using Info = eic::telescope::streaming::MosaixTimeframeInfo;
using Json = nlohmann::json;

Json rational(const Info::Tick& value) {
  return Json::array({value.numerator, value.denominator});
}

double nominalNs(const Info::Tick& seconds) {
  if (!seconds.denominator) throw std::runtime_error("invalid MOSAIX nominal time");
  return static_cast<long double>(seconds.numerator) * 1.e9L / seconds.denominator;
}

double relativeNs(const Info::Tick& tick,const Info& tf) {
  if(!tick.denominator || !tf.boardHz)
    throw std::runtime_error("invalid MOSAIX clock");
  using Wide = unsigned __int128;
  const auto base=Wide(tf.start)*tick.denominator;
  if(Wide(tick.numerator)<base) throw std::runtime_error("window precedes parent");
  return static_cast<long double>(Wide(tick.numerator)-base)*1.e9L/
         (static_cast<long double>(tf.boardHz)*tick.denominator);
}

struct WindowTime {
  double start;
  double width;
};

WindowTime windowTime(const Info::Hit& window, const Info& tf, double fallback) {
  if (tf.timeBasis != Info::TimeBasis::BoardTicks) {
    if (!window.nominal || !window.nominal->durationSeconds.numerator ||
        !window.nominal->durationSeconds.denominator ||
        (tf.timeBasis == Info::TimeBasis::DirectNominalWindow) !=
            window.nominal->absoluteWindow.has_value())
      throw std::runtime_error("invalid MOSAIX nominal window");
    return {nominalNs(window.nominal->startSeconds), nominalNs(window.nominal->durationSeconds)};
  }
  if (window.nominal) throw std::runtime_error("unexpected MOSAIX nominal window");
  const auto start = relativeNs(window.start, tf);
  return {start, window.end ? relativeNs(*window.end, tf) - start : fallback};
}

const char* timeBasisName(Info::TimeBasis basis) {
  switch (basis) {
  case Info::TimeBasis::BoardTicks: return "board_ticks";
  case Info::TimeBasis::DirectNominalWindow: return "nominal_window";
  case Info::TimeBasis::TfRelativeWindow: return "tf_relative_window";
  }
  throw std::runtime_error("unknown MOSAIX time basis");
}
size_t rawIndex(const edm4eic::TrackerHit& hit,const edm4eic::RawTrackerHitCollection& raws) {
  const auto raw=hit.getRawHit();
  if(!raw.isAvailable()) throw std::runtime_error("MOSAIX RecHit is missing raw-hit relation");
  const auto oid=raw.getObjectID();
  if(oid.index<0 || size_t(oid.index)>=raws.size())
    throw std::runtime_error("MOSAIX raw hit index out of range");
  const auto expected=raws.at(size_t(oid.index));
  if(expected.getObjectID().collectionID!=oid.collectionID ||
     expected.getCellID()!=hit.getCellID())
    throw std::runtime_error("MOSAIX RecHit/raw-hit relation mismatch");
  return size_t(oid.index);
}
} // namespace

TimeframeSplitter::TimeframeSplitter() {
  SetTypeName(NAME_OF_THIS);
  SetParentLevel(JEventLevel::Timeslice);
  SetChildLevel(JEventLevel::PhysicsEvent);
}

void TimeframeSplitter::buildPhysicsEventMap(const JEvent& parent) {
  const auto* tf=parent.GetSingle<Info>();
  const auto* raws=m_rawTrackerHits_inCol();
  const auto* recs=m_trackerHits_inCol();
  if (!tf->activeLayerMask || (tf->activeLayerMask >> m_config.nLayers))
    throw std::runtime_error("MOSAIX readout mask exceeds the physical layer layout");
  if (m_trackingLayerMask() & ~unsigned(tf->activeLayerMask))
    throw std::runtime_error("MOSAIX tracking requested a layer outside the readout mask");
  if(tf->index!=parent.GetEventNumber() || tf->hits.size()!=raws->size())
    throw std::runtime_error("MOSAIX timeframe metadata/hit mismatch");

  if (!parent.GetSingleStrict<MosaixTimeframeSelection>(selectionTag)->accepted) {
    m_physicsEventMap.clear();
    m_rawHitIndices.clear();
    m_links = nullptr;
    return;
  }

  std::vector<TrackCandidateFinder::Hit> hits;
  hits.reserve(recs->size());
  // MOSAIX extension: use the representative for time selection and keep
  // every constituent for the child. Legacy producers have no link table.
  const auto links = parent.Get<MosaixClusterLinks>(clusterTag, false);
  m_links = links.empty() ? nullptr : links.front();
  if (links.size() > 1 || (m_links && m_links->members.size() != recs->size()))
    throw std::runtime_error("MOSAIX cluster relation count mismatch");
  m_rawHitIndices.clear();
  m_rawHitIndices.reserve(recs->size());
  auto& cfg=m_config;
  if (m_eventIdentification() != "time" && m_eventIdentification() != "track")
    throw std::invalid_argument("event_identification must be time or track");
  cfg.searchTimeNs=m_searchTimeNs();
  cfg.minCoincidentLayers=m_minCoincidentLayers();
  cfg.recoveryMinLayers=m_recoveryMinLayers();
  cfg.recoveryMaxResidualZ=m_recoveryMaxResidualZ();
  cfg.timeResolution_MOSAIX=m_timeResolution_MOSAIX();
  cfg.searchWindowRange=m_searchWindowRange();
  cfg.minTrackHits=m_minTrackHits();
  cfg.minCommonHits=m_minCommonHits();
  cfg.maxInitialSlope=m_maxInitialSlope();
  cfg.maxResidual=m_maxResidual();
  cfg.preferredSeedResidual=m_preferredSeedResidual();
  for(size_t i=0;i<recs->size();++i) {
    const auto rec=recs->at(i);
    const auto idx=rawIndex(rec,*raws);
    if (m_links && (m_links->members[i].empty() || m_links->members[i].front() != idx))
      throw std::runtime_error("MOSAIX cluster representative mismatch");
    m_rawHitIndices.push_back(idx);
    const auto& window=tf->hits.at(idx);
    // Keep the full Timeslice for monitoring and retain original RecHit indices.
    if (m_trackingLayerMask() && !(m_trackingLayerMask() & (1u << window.layer))) continue;
    if(window.late && !m_includeLateHits()) continue;
    if(tf->timeBasis == Info::TimeBasis::BoardTicks &&
       (!window.closed || !window.end) && !m_includeIncompleteWindows())
      continue;
    const auto time = windowTime(window, *tf, cfg.timeResolution_MOSAIX);
    const auto p=rec.getPosition();
    hits.push_back({i,window.layer,p.x,p.y,p.z,time.start,time.start+time.width});
  }
  // Event identification is independent of whether a spatial seed exists.
  m_physicsEventMap = m_eventIdentification() == "time"
      ? TrackCandidateFinder::findTimeClusters(hits, cfg)
      : TrackCandidateFinder::find(hits, cfg);
}

TimeframeSplitter::Result TimeframeSplitter::Unfold(const JEvent& parent,JEvent& child,
                                                     int child_idx) {
  if (child_idx == 0) {
    buildPhysicsEventMap(parent);
    if (auto stats = mosaix::monitoring::RunStatistics::get(GetApplication()))
      stats->change(parent.GetRunNumber(), [&](auto& run) { run.candidates += m_physicsEventMap.size(); });
    if (!m_parentAudit().empty()) {
      using Assignment = ::telescope::GeometryAlignmentService::Assignment;
      const auto assignments = parent.Get<Assignment>(::telescope::kMosaixAlignmentAssignment, false);
      Json record{{"run", parent.GetRunNumber()}, {"tfID", parent.GetEventNumber()},
                  {"children", m_physicsEventMap.size()}, {"hits", m_rawTrackerHits_inCol()->size()}};
      if (!assignments.empty()) {
        if (assignments.size() != 1 || !assignments.front()->snapshot)
          throw std::runtime_error("Invalid MOSAIX parent alignment for audit");
        record["alignmentVersion"] = assignments.front()->snapshot->version;
        record["inputSequence"] = assignments.front()->sequence;
      }
      std::ofstream audit;
      audit.exceptions(std::ios::failbit | std::ios::badbit);
      audit.open(m_parentAudit(), std::ios::app);
      audit << record.dump() << std::endl;
    }
  }
  if(m_physicsEventMap.empty()) return Result::KeepChildNextParent;
  if(child_idx<0 || size_t(child_idx)>=m_physicsEventMap.size())
    throw std::runtime_error("MOSAIX PhysicsEvent index out of range");
  const auto* tf=parent.GetSingle<Info>();
  const auto& candidate=m_physicsEventMap.at(size_t(child_idx));
  const auto* header=m_eventHeader_inCol();
  if(header->size()!=1 || header->at(0).getEventNumber()!=tf->index)
    throw std::runtime_error("MOSAIX parent EventHeader mismatch");
  if(m_NewEventCount==std::numeric_limits<uint64_t>::max())
    throw std::runtime_error("MOSAIX PhysicsEvent number overflow");

  child.SetRunNumber(parent.GetRunNumber());
  child.SetEventNumber(m_NewEventCount);
  auto eventHeader=header->at(0).clone();
  eventHeader.setEventNumber(m_NewEventCount++);
  // Keep actual run number and TF boundary timestamp. Candidate time is not
  // a measured particle arrival time, so store the selected ranges separately.
  m_eventHeader_outCol()->push_back(eventHeader);

  Json hitMetadata=Json::array();
  auto paths = std::make_unique<MosaixCandidatePaths>();
  if (m_eventIdentification() == "time") paths->seedSearch = m_config;
  paths->activeLayerMask = m_trackingLayerMask() ? m_trackingLayerMask() : tf->activeLayerMask;
  for(const auto hitId:candidate.hitIds) {
    const auto rawId=m_rawHitIndices.at(hitId);
    const auto& window=tf->hits.at(rawId);
    const auto childHitIndex = paths->layers.size();
    paths->layers.push_back(window.layer);
    if (std::binary_search(candidate.forwardHitIds.begin(), candidate.forwardHitIds.end(), hitId))
      paths->forward.push_back(childHitIndex);
    if (std::binary_search(candidate.backwardHitIds.begin(), candidate.backwardHitIds.end(), hitId))
      paths->backward.push_back(childHitIndex);
    const auto firstRaw = m_rawTrackerHits_outCol()->size();
    auto raw=m_rawTrackerHits_inCol()->at(rawId).clone();
    m_rawTrackerHits_outCol()->push_back(raw);
    auto rec=m_trackerHits_inCol()->at(hitId).clone();
    rec.setRawHit(raw);
    // Timestamp is the lower bound, not window midpoint or actual hit time.
    const auto time = windowTime(window, *tf, m_timeResolution_MOSAIX());
    rec.setTime(static_cast<float>(time.start));
    rec.setTimeError(static_cast<float>(time.width));
    m_trackerHits_outCol()->push_back(rec);
    hitMetadata.push_back({{"parentRecHitIndex",hitId},{"parentRawHitIndex",rawId},
      {"layer",window.layer},{"sequence",window.sequence ? Json(*window.sequence) : Json(nullptr)},
      {"windowStart",window.nominal ? Json(nullptr) : rational(window.start)},
      {"windowEnd",window.end ? rational(*window.end) : Json(nullptr)},
      {"closed",window.closed},{"late",window.late}});
    // MOSAIX extension: persist both sides of the many-to-one mapping.
    // Child RawHits are contiguous per cluster, in parent input order.
    if (m_links) {
      const auto& members = m_links->members.at(hitId);
      for (size_t i = 1; i < members.size(); ++i)
        m_rawTrackerHits_outCol()->push_back(m_rawTrackerHits_inCol()->at(members[i]).clone());
      hitMetadata.back()["parentRawHitIndices"] = members;
      hitMetadata.back()["firstChildRawHitIndex"] = firstRaw;
    }
    if (window.nominal) {
      const auto& nominal = *window.nominal;
      hitMetadata.back()["nominalWindow"] = {
        {"relativeWindow", nominal.relativeWindow},
        {"startSeconds", rational(nominal.startSeconds)},
        {"durationSeconds", rational(nominal.durationSeconds)}
      };
      if (nominal.absoluteWindow)
        hitMetadata.back()["nominalWindow"]["absoluteWindow"] = *nominal.absoluteWindow;
    }
  }

  // Preserve original TF identity and exact board-clock bounds in child PODIO.
  // Existing collectors can persist the Frame without a new EDM data model.
  auto frame=std::make_unique<podio::Frame>();
  Json metadata{
    {"schema","mosaix-physics-event-v1"},{"tfID",tf->index},{"eventID",child_idx},
    {"run",header->at(0).getRunNumber()},{"physicsEventNumber",child.GetEventNumber()},
    {"timeBasis",timeBasisName(tf->timeBasis)},
    {"tfComplete",tf->complete},
    {"nLayers",candidate.nLayers},{"hits",std::move(hitMetadata)}
  };
  if (paths->seedSearch) {
    metadata["eventIdentification"] = "time";
    metadata["peakTimeNs"] = candidate.peakTimeNs;
    metadata["searchTimeNs"] = m_searchTimeNs();
    metadata["recoveredZ"] = candidate.recovered;
  } else {
    metadata["forwardHitIds"] = candidate.forwardHitIds;
    metadata["backwardHitIds"] = candidate.backwardHitIds;
    metadata["commonHitIds"] = candidate.commonHitIds;
    metadata["residualMM"] = candidate.residual;
  }
  if (tf->timeBasis == Info::TimeBasis::DirectNominalWindow) {
    if (!tf->triggerIds) throw std::runtime_error("missing direct MXCR trigger IDs");
    metadata["triggerIds"] = *tf->triggerIds;
  } else if (tf->timeBasis == Info::TimeBasis::BoardTicks) {
    metadata["boardHz"] = tf->boardHz;
    metadata["tfStart"] = tf->start;
    metadata["tfEnd"] = tf->end;
  } else if (tf->triggerIds) {
    throw std::runtime_error("unexpected MXTF trigger IDs");
  }
  using Assignment = ::telescope::GeometryAlignmentService::Assignment;
  const auto alignments = parent.Get<Assignment>(::telescope::kMosaixAlignmentAssignment, false);
  if (!alignments.empty()) {
    if (alignments.size() != 1 || !alignments.front()->snapshot ||
        alignments.front()->sequence != tf->index)
      throw std::runtime_error("MOSAIX parent alignment identity mismatch");
    auto assignment = std::make_unique<Assignment>(*alignments.front());
    if (auto* app = GetApplication()) {
      auto* params = app->GetJParameterManager();
      if (params->Exists("telescope_zmq_source:run_id"))
        frame->putParameter("MosaixRunID", params->GetParameterValue<std::string>("telescope_zmq_source:run_id"));
    }
    metadata["alignmentVersion"] = assignment->snapshot->version;
    metadata["inputSequence"] = assignment->sequence;
    child.Insert(assignment.get());
    assignment.release();
  }
  if (!m_setProvenance().empty()) {
    if (!m_setMetadata)
      m_setMetadata.emplace(Json::parse(std::ifstream(m_setProvenance())));
    m_setMetadata->annotate(metadata, frame->getParameter<std::string>("MosaixRunID").value());
  }
  frame->putParameter("MosaixPhysicsEvent", metadata.dump());
  child.Insert(frame.get());
  frame.release();
  auto view = std::make_unique<MosaixParentHitView>(
      MosaixParentHitView{m_rawTrackerHits_inCol(), m_trackerHits_inCol(), m_links});
  child.Insert(view.get());
  view.release();
  child.Insert(paths.get(), "MosaixCandidatePaths");
  paths.release();

  return size_t(child_idx)+1==m_physicsEventMap.size()
    ? Result::NextChildNextParent : Result::NextChildKeepParent;
}
} // namespace eicrecon::telescope::splitting
