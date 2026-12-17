// Opt-in PhysicsEvent sink for validating the MOSAIX unfolder independently of tracking.
#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <JANA/JEventProcessor.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4eic/TrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <podio/Frame.h>
#include <nlohmann/json.hpp>
#include <cstdint>
#include <fstream>
#include <mutex>
#include <set>
#include <stdexcept>

namespace {
class MosaixChildAudit final : public JEventProcessor {
  std::ofstream output;
  std::mutex mutex;
public:
  explicit MosaixChildAudit(const std::string& path) {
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
    if(raw->size()!=rec->size() || rec->size()!=hits.size() || header->size()!=1 ||
       header->at(0).getEventNumber()!=event->GetEventNumber() ||
       header->at(0).getRunNumber()!=static_cast<uint32_t>(event->GetRunNumber()) ||
       metadata.at("physicsEventNumber").get<uint64_t>()!=event->GetEventNumber() ||
       metadata.at("tfID").get<uint64_t>()!=event->GetParentNumber(JEventLevel::Timeslice))
      throw std::runtime_error("MOSAIX child identity/collection mismatch");
    std::set<unsigned> layers,commonLayers;
    const auto common=metadata.at("commonHitIds").get<std::set<size_t>>();
    auto records=nlohmann::json::array();
    for(size_t i=0;i<rec->size();++i) {
      const auto hit=rec->at(i);
      const auto relation=hit.getRawHit();
      if(!relation.isAvailable() ||
         relation.getObjectID().collectionID!=raw->at(i).getObjectID().collectionID ||
         relation.getObjectID().index!=raw->at(i).getObjectID().index)
        throw std::runtime_error("MOSAIX child raw-hit relation mismatch");
      layers.insert(hits.at(i).at("layer").get<unsigned>());
      if(common.count(hits.at(i).at("parentRecHitIndex").get<size_t>()))
        commonLayers.insert(hits.at(i).at("layer").get<unsigned>());
      const auto p=hit.getPosition();
      records.push_back({{"cellID",hit.getCellID()},{"positionMM",{p.x,p.y,p.z}},
                         {"timeNS",hit.getTime()},{"timeErrorNS",hit.getTimeError()}});
    }
    if(layers.size()<3 || commonLayers.size()<3 || layers.size()!=metadata.at("nLayers").get<size_t>())
      throw std::runtime_error("MOSAIX child has fewer than 3 required distinct layers");
    metadata["recHits"]=std::move(records);
    std::lock_guard lock(mutex);
    output<<metadata.dump()<<std::endl;
  }
};
}
extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  std::string path;
  app->SetDefaultParameter("mosaix_child_audit:output",path,"PhysicsEvent audit JSONL");
  if(path.empty()) throw std::runtime_error("set mosaix_child_audit:output");
  app->Add(new MosaixChildAudit(path));
}
