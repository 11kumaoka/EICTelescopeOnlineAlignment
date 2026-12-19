#pragma once
// Only compiled into the validation plugin. Stall an actual callback at a
// reproducible boundary until the external test harness releases it.
#include <chrono>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <thread>
inline void stopTestBarrier(const std::string& stage, uint64_t seq) {
  const char* target = std::getenv("MOSAIX_TEST_BARRIER");
  if (!target || stage + ":" + std::to_string(seq) != target) return;
  std::ofstream("barrier.ready") << stage << ' ' << seq;
  for (int i = 0; i < 12000; ++i) {
    if (std::filesystem::exists("barrier.release")) return;
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
  }
  throw std::runtime_error("Test barrier timed out");
}
