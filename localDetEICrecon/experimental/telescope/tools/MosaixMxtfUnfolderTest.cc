#include "splitting/MosaixTimeframeSelectionFactory.h"
#include "splitting/TimeframeSplitter.h"
#include "MosaixTimeframeConversion.h"
#include "MosaixTimeframeSerialization.h"

#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <JANA/JEventProcessor.h>
#include <JANA/JEventSource.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4eic/TrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <nlohmann/json.hpp>
#include <podio/Frame.h>

#include <atomic>
#include <iostream>
#include <memory>
#include <stdexcept>

namespace {
using namespace eic::telescope::streaming;

class FixtureSource final : public JEventSource {
  unsigned count{};
public:
  explicit FixtureSource(JApplication* app) : JEventSource("mxtf-fixture", app) {
    SetLevel(JEventLevel::Timeslice);
    SetCallbackStyle(CallbackStyle::ExpertMode);
  }
  Result Emit(JEvent& event) override {
    if (count == 3) return Result::FailureFinished;
    MosaixTimeframe input{count, {}};
    if (count >= 1) {
      for (std::uint8_t layer = 0; layer < 6; ++layer)
        input.hits.push_back({layer, 0, 0, 0, layer == 5 ? 2u : 1u});
    }
    if (count == 2) input.hits.push_back({0, 0, 1, 0, 1u});
    ++count;
    auto converted = convertMosaixTimeframe(serializeMosaixCommonTimeframe(input), {.runNumber = 42});
    edm4eic::TrackerHitCollection recs;
    const auto& raws = converted.frame.get<edm4eic::RawTrackerHitCollection>("MosaixRawHits");
    for (std::size_t i = 0; i < raws.size(); ++i) {
      auto rec = recs.create();
      rec.setCellID(raws.at(i).getCellID());
      rec.setRawHit(raws.at(i));
      rec.setPosition({float(250 + i * 50), 0.f, 0.f});
    }
    converted.frame.put(std::move(recs), "MosaixRecHits");
    event.SetEventNumber(input.timeframeId);
    event.SetRunNumber(42);
    auto frame = std::make_unique<podio::Frame>(std::move(converted.frame));
    auto info = std::make_unique<MosaixTimeframeInfo>(std::move(converted.info));
    auto* owned = frame.get();
    event.Insert(owned);
    frame.release();
    event.InsertCollectionAlreadyInFrame<edm4hep::EventHeader>(owned->get("EventHeader"), "EventHeader");
    event.InsertCollectionAlreadyInFrame<edm4eic::RawTrackerHit>(owned->get("MosaixRawHits"), "MosaixRawHits");
    event.InsertCollectionAlreadyInFrame<edm4eic::TrackerHit>(owned->get("MosaixRecHits"), "MosaixRecHits");
    event.Insert(info.get());
    info.release();
    return Result::Success;
  }
};

class ChildAudit final : public JEventProcessor {
public:
  std::atomic<unsigned> count{};
  ChildAudit() { SetLevel(JEventLevel::PhysicsEvent); }
  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* frame = event->GetSingle<podio::Frame>();
    const auto doc = nlohmann::json::parse(frame->getParameter<std::string>("MosaixPhysicsEvent").value());
    const auto* recs = event->GetCollection<edm4eic::TrackerHit>("MosaixRecHits");
    const auto* raws = event->GetCollection<edm4eic::RawTrackerHit>("MosaixRawHits");
    if (doc.at("timeBasis") != "tf_relative_window" || doc.at("tfID") != 1 ||
        doc.contains("triggerIds") || doc.contains("boardHz") || doc.contains("tfStart") ||
        recs->size() != 6 || raws->size() != 6 || doc.at("hits").size() != 6)
      throw std::runtime_error("MXTF child identity or provenance mismatch");
    for (std::size_t i = 0; i < recs->size(); ++i) {
      const auto& hit = doc.at("hits").at(i);
      const auto& nominal = hit.at("nominalWindow");
      const auto window = hit.at("layer") == 5 ? 2 : 1;
      if (!hit.at("sequence").is_null() || nominal.contains("absoluteWindow") ||
          nominal.at("relativeWindow") != window ||
          nominal.at("startSeconds") != nlohmann::json::array({window * 50'000'000LL, 1'000'000'000'000LL}) ||
          recs->at(i).getTime() != window * 50'000.f ||
          recs->at(i).getTimeError() != 50'000.f ||
          recs->at(i).getRawHit().getObjectID() != raws->at(i).getObjectID())
        throw std::runtime_error("MXTF child hit timing or association mismatch");
    }
    ++count;
  }
};
} // namespace

int main() {
  try {
    JApplication app;
    app.SetParameterValue("jana:loglevel", "off");
    app.SetParameterValue("nthreads", 1);
    app.SetParameterValue("MosaixTimeframeSelection:max_raw_hits_per_tf", 6);
    eicrecon::telescope::splitting::MosaixTimeframeSelectionFactory::install(&app);
    app.Add(new FixtureSource(&app));
    auto* splitter = new eicrecon::telescope::splitting::TimeframeSplitter;
    splitter->SetPrefix("MosaixTimeframeSplitter");
    splitter->WireInputs(JEventLevel::Timeslice, {},
                         {"EventHeader", "MosaixRawHits", "MosaixRecHits"}, {}, {});
    splitter->WireOutputs(JEventLevel::PhysicsEvent,
                          {"EventHeader", "MosaixRawHits", "MosaixRecHits"}, {}, false);
    app.Add(splitter);
    auto* audit = new ChildAudit;
    app.Add(audit);
    app.Run();
    if (audit->count != 1) throw std::runtime_error("wrong MXTF child count");
    std::cout << "MXTF Timeslice -> PhysicsEvent passed\n";
    return 0;
  } catch (const std::exception& error) {
    std::cerr << "MXTF unfolder test failed: " << error.what() << '\n';
    return 1;
  }
}
