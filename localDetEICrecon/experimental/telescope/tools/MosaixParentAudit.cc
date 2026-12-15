// Optional Timeslice-only validation sink. No unfolding or hit selection.
#include "MosaixTimeframeInfo.h"
#include <mutex>
#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <JANA/JEventProcessor.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <podio/Frame.h>
#include <nlohmann/json.hpp>
#include <fstream>
#include <stdexcept>

namespace {
class MosaixParentAudit final : public JEventProcessor {
  std::ofstream output;
public:
  explicit MosaixParentAudit(const std::string& path) {
    SetLevel(JEventLevel::Timeslice);
    output.exceptions(std::ios::failbit | std::ios::badbit);
    output.open(path, std::ios::out | std::ios::app);
  }
  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* frame = event->GetSingle<podio::Frame>();
    const auto& header = event->GetCollection<edm4hep::EventHeader>("EventHeader")->at(0);
    const auto* hits = event->GetCollection<edm4eic::RawTrackerHit>("MosaixRawHits");
    const auto* parent = event->GetSingle<eic::telescope::streaming::MosaixTimeframeInfo>();
    if (parent->index != event->GetEventNumber() || parent->hits.size() != hits->size() ||
        event->GetLevel() != JEventLevel::Timeslice ||
        event->GetEventNumber() != header.getEventNumber() ||
        event->GetRunNumber() != header.getRunNumber())
      throw std::runtime_error("unexpected parent identity");
    auto values = nlohmann::json::array();
    for (const auto hit : *hits)
      values.push_back({hit.getCellID(), hit.getCharge(), hit.getTimeStamp()});
    const auto metadata = frame->getParameter<std::string>("MosaixTimeframe").value();
    const auto record = nlohmann::json::array({header.getEventNumber(), header.getRunNumber(),
        header.getTimeStamp(), header.getWeight(), values, metadata});
    std::lock_guard<std::mutex> lock(mutex);
    output << record.dump() << std::endl;
  }
private:
  std::mutex mutex;
};
} // namespace

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  std::string path;
  app->SetDefaultParameter("mosaix_audit:output", path, "Parent JEvent validation JSONL");
  if (path.empty()) throw std::runtime_error("set mosaix_audit:output");
  app->Add(new MosaixParentAudit(path));
}
