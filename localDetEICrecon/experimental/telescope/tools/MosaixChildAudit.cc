// Opt-in PhysicsEvent sink for validating the MOSAIX unfolder independently of tracking.
#include "../splitting/MosaixClusterLinks.h"
#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <JANA/JEventProcessor.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4eic/TrackParametersCollection.h>
#include <edm4eic/TrackSeedCollection.h>
#include <edm4eic/TrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <podio/Frame.h>
#include <nlohmann/json.hpp>
#include <algorithm>
#include <cstdint>
#include <fstream>
#include <mutex>
#include <set>
#include <stdexcept>

namespace {
class MosaixChildAudit final : public JEventProcessor {
  std::ofstream output;
  std::mutex mutex;
  bool checkSeeds;
public:
  MosaixChildAudit(const std::string& path, bool seeds) : checkSeeds(seeds) {
    SetLevel(JEventLevel::PhysicsEvent);
    output.exceptions(std::ios::failbit | std::ios::badbit);
    output.open(path,std::ios::out | std::ios::app);
  }

  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* frame=event->GetSingle<podio::Frame>();
    const auto* raw=event->GetCollection<edm4eic::RawTrackerHit>("MosaixRawHits");
    const auto* rec=event->GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
    const auto* header=event->GetCollection<edm4hep::EventHeader>("EventHeader");
    auto metadata=nlohmann::json::parse(frame->getParameter<std::string>("MosaixPhysicsEvent").value());
    const auto& hits=metadata.at("hits");
    if(rec->size()!=hits.size() || header->size()!=1 ||
       header->at(0).getEventNumber()!=event->GetEventNumber() ||
       header->at(0).getRunNumber()!=static_cast<uint32_t>(event->GetRunNumber()) ||
       metadata.at("physicsEventNumber").get<uint64_t>()!=event->GetEventNumber() ||
       metadata.at("tfID").get<uint64_t>()!=event->GetParentNumber(JEventLevel::Timeslice))
      throw std::runtime_error("MOSAIX child identity/collection mismatch");
    const auto& parent = event->GetParent(JEventLevel::Timeslice);
    const auto* parentRaw = parent.GetCollection<edm4eic::RawTrackerHit>("MosaixRawHits");
    const auto* parentRec = parent.GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
    // MOSAIX extension: verify every copied RawHit against the parent
    // cluster table rather than assuming equal RawHit and RecHit indices.
    using namespace eicrecon::telescope::splitting;
    const auto tables = parent.Get<MosaixClusterLinks>(clusterTag, false);
    const auto* links = tables.empty() ? nullptr : tables.front();
    if (tables.size() > 1 || (links ? links->members.size() : parentRaw->size()) != parentRec->size())
      throw std::runtime_error("MOSAIX parent RawHit/RecHit count mismatch");
    auto rawRecords = nlohmann::json::array();
    std::set<unsigned> layers,commonLayers;
    const auto common=metadata.at("commonHitIds").get<std::set<size_t>>();
    auto records=nlohmann::json::array();
    for(size_t i=0;i<rec->size();++i) {
      const auto hit=rec->at(i);
      const auto first = rawRecords.size();
      const auto source = raw->at(first);
      const auto original = parentRaw->at(hits.at(i).at("parentRawHitIndex").get<size_t>());
      const auto reconstructed = parentRec->at(hits.at(i).at("parentRecHitIndex").get<size_t>());
      if (original.getCellID() != source.getCellID() || original.getCharge() != source.getCharge() ||
          original.getTimeStamp() != source.getTimeStamp() || source.getCellID() != hit.getCellID() ||
          reconstructed.getRawHit().getObjectID() != original.getObjectID() ||
          reconstructed.getPosition() != hit.getPosition())
        throw std::runtime_error("MOSAIX parent/child hit mismatch");
      if (links) {
        const auto& members = links->members.at(hits.at(i).at("parentRecHitIndex").get<size_t>());
        if (hits.at(i).at("parentRawHitIndices") != members ||
            hits.at(i).at("firstChildRawHitIndex") != first ||
            hits.at(i).at("parentRawHitIndex") != members.at(0))
          throw std::runtime_error("MOSAIX child cluster indices mismatch");
        for (auto index : members) {
          const auto src = parentRaw->at(index);
          const auto dst = raw->at(rawRecords.size());
          if (src.getCellID() != dst.getCellID() || src.getCharge() != dst.getCharge() ||
              src.getTimeStamp() != dst.getTimeStamp())
            throw std::runtime_error("MOSAIX child cluster member mismatch");
          rawRecords.push_back({dst.getCellID(), dst.getCharge(), dst.getTimeStamp()});
        }
      } else {
        rawRecords.push_back({source.getCellID(), source.getCharge(), source.getTimeStamp()});
      }
      const auto relation=hit.getRawHit();
      if(!relation.isAvailable() ||
         relation.getObjectID().collectionID!=source.getObjectID().collectionID ||
         relation.getObjectID().index!=source.getObjectID().index)
        throw std::runtime_error("MOSAIX child raw-hit relation mismatch");
      layers.insert(hits.at(i).at("layer").get<unsigned>());
      if(common.count(hits.at(i).at("parentRecHitIndex").get<size_t>()))
        commonLayers.insert(hits.at(i).at("layer").get<unsigned>());
      const auto p=hit.getPosition();
      records.push_back({{"cellID",hit.getCellID()},{"positionMM",{p.x,p.y,p.z}},
                         {"timeNS",hit.getTime()},{"timeErrorNS",hit.getTimeError()}});
    }
    if (rawRecords.size() != raw->size()) throw std::runtime_error("Unlinked MOSAIX child RawHit");
    if(layers.size()<3 || commonLayers.size()<3 || layers.size()!=metadata.at("nLayers").get<size_t>())
      throw std::runtime_error("MOSAIX child has fewer than 3 required distinct layers");
    metadata["rawHits"]=std::move(rawRecords);
    metadata["recHits"]=std::move(records);
    if (checkSeeds) {
      const auto* seeds = event->GetCollection<edm4eic::TrackSeed>("MosaixSeeds");
      const auto* parameters = event->GetCollection<edm4eic::TrackParameters>("MosaixSeedParameters");
      if (seeds->size() != parameters->size()) throw std::runtime_error("MOSAIX seed parameter mismatch");
      auto paths = nlohmann::json::array();
      for (size_t i = 0; i < seeds->size(); ++i) {
        const auto seed = seeds->at(i);
        if (!seed.getParams().isAvailable() ||
            seed.getParams().getObjectID() != parameters->at(i).getObjectID())
          throw std::runtime_error("MOSAIX seed parameter relation mismatch");
        std::set<unsigned> seedLayers;
        std::vector<size_t> path;
        for (const auto hit : seed.getHits()) {
          const auto id = hit.getObjectID();
          if (!hit.isAvailable() || id.index < 0 || size_t(id.index) >= rec->size() ||
              id != rec->at(size_t(id.index)).getObjectID() ||
              !seedLayers.insert(hits.at(id.index).at("layer").get<unsigned>()).second)
            throw std::runtime_error("MOSAIX seed hit relation or layer mismatch");
          path.push_back(hits.at(id.index).at("parentRecHitIndex").get<size_t>());
        }
        std::sort(path.begin(), path.end());
        paths.push_back(path);
      }
      metadata["seedPaths"] = std::move(paths);
    }
    std::lock_guard lock(mutex);
    output<<metadata.dump()<<std::endl;
  }
};
}
extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  std::string path;
  bool checkSeeds = false;
  app->SetDefaultParameter("mosaix_child_audit:output",path,"PhysicsEvent audit JSONL");
  if(path.empty()) throw std::runtime_error("set mosaix_child_audit:output");
  app->SetDefaultParameter("mosaix_child_audit:check_seeds", checkSeeds, "Audit child MOSAIX seeds");
  app->Add(new MosaixChildAudit(path, checkSeeds));
}
