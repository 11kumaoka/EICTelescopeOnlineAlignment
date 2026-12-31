#pragma once

#include "../MosaixLayout.h"

#include <JANA/JApplication.h>
#include <array>
#include <chrono>
#include <cstdint>
#include <map>
#include <mutex>
#include <optional>

namespace mosaix::monitoring {

// Shared by the source and both JANA levels. Never do I/O under this lock.
struct RunStatistics final : JService {
  using Clock = std::chrono::steady_clock;
  using Count = std::uint64_t;
  struct Run {
    Clock::time_point start = Clock::now(), last = start;
    Count received{}, processed{}, beam{}, coincident{}, candidates{}, tracks{}, records{};
    Count updates{}, rollbacks{}, version{};
    unsigned mask{};
    bool windows = true;
    std::array<Count, mosaix_layers::maxCount> layers{};
    std::map<Count, Count> committed;
  };
  std::mutex mutex;
  std::map<int, Run> runs;

  template<class F> void change(int number, F update) {
    std::lock_guard lock(mutex);
    auto& run = runs[number];
    update(run);
    run.last = Clock::now();
  }

  static std::shared_ptr<RunStatistics> get(JApplication* app) {
    if (!app) return {};
    auto* params = app->GetJParameterManager();
    constexpr auto key = "MosaixMonitoring:statisticsEnabled";
    if (!params->Exists(key) || !params->GetParameterValue<bool>(key)) return {};
    return app->GetService<RunStatistics>();
  }
};

} // namespace mosaix::monitoring
