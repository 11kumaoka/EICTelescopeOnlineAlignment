// Validation only. Timestamp materialization, independent of transport ACKs.
#include <JANA/JApplication.h>
#include <JANA/JEventProcessor.h>
#include <edm4eic/TrackCollection.h>
#include <edm4eic/TrackerHitCollection.h>
#include <chrono>
#include <fstream>
#include <mutex>

namespace {
class StageTimer final : public JEventProcessor {
  std::ofstream output;
  std::mutex mutex;
  const bool parent, fit;
  static auto now() {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
  }

public:
  StageTimer(const std::string& path, bool parent, bool fit) : parent(parent), fit(fit) {
    SetLevel(parent ? JEventLevel::Timeslice : JEventLevel::PhysicsEvent);
    output.exceptions(std::ios::badbit | std::ios::failbit);
    output.open(path);
  }
  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto tf = parent ? event->GetEventNumber() : event->GetParentNumber(JEventLevel::Timeslice);
    const auto start = now();
    const auto n = fit ? event->GetCollection<edm4eic::Track>("MosaixTracks")->size()
                       : event->GetCollection<edm4eic::TrackerHit>("MosaixRecHits")->size();
    const auto done = now();
    std::lock_guard lock(mutex);
    output << tf << ' ' << event->GetEventNumber() << ' ' << start << ' ' << done << ' ' << n << '\n';
  }
  void Finish() override { output.close(); }
};
}

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  std::string path;
  bool parent = false, fit = false;
  app->SetDefaultParameter("stage:output", path, "Completion timestamps");
  app->SetDefaultParameter("stage:parent", parent, "Measure parent reconstruction");
  app->SetDefaultParameter("stage:fit", fit, "Demand post-ambiguity EDM tracks");
  app->Add(new StageTimer(path, parent, fit));
}
