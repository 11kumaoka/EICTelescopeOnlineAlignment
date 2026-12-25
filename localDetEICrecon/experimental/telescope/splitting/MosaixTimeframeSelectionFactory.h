#pragma once

#include "MosaixTimeframeSelection.h"
#include <JANA/JApplication.h>
#include <JANA/JEvent.h>
#include <JANA/JFactoryGenerator.h>
#include <JANA/JFactoryT.h>
#include <edm4eic/RawTrackerHitCollection.h>
#include <stdexcept>
#include <vector>

namespace eicrecon::telescope::splitting {

class MosaixTimeframeSelectionFactory final : public JFactoryT<MosaixTimeframeSelection> {
  using Selection = MosaixTimeframeSelection;
  static constexpr auto parameter = "MosaixTimeframeSelection:max_raw_hits_per_tf";
  std::size_t limit = 0;

public:
  MosaixTimeframeSelectionFactory() {
    SetLevel(JEventLevel::Timeslice);
    SetTag(selectionTag);
  }

  static void install(JApplication* app) {
    int maximum = 0;
    app->SetDefaultParameter(parameter, maximum, "Maximum raw hits across all readout layers per TF (0 disables)");
    if (maximum < 0) throw std::invalid_argument("max_raw_hits_per_tf must be non-negative");
    app->Add(new JFactoryGeneratorT<MosaixTimeframeSelectionFactory>());
  }

private:
  void Init() override {
    limit = GetApplication()->GetParameterValue<int>(parameter);
  }

  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto count = event->GetCollection<edm4eic::RawTrackerHit>("MosaixRawHits")->size();
    const bool accepted = !limit || count <= limit;
    Set(std::vector<Selection*>{new Selection{accepted, count,
        accepted ? Selection::Reason::None : Selection::Reason::MaxRawHitsExceeded}});
  }
};

} // namespace eicrecon::telescope::splitting
