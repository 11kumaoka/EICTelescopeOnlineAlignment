#pragma once

#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <utility>

namespace telescope {

// Payload is the complete detector correction, including inherited transforms.
template <typename Payload>
class AlignmentService {
public:
  using Sequence = std::uint64_t;
  using Version = std::uint64_t;

  struct Snapshot {
    Version version;
    Payload correction;
  };
  using SnapshotPtr = std::shared_ptr<const Snapshot>;

  struct Assignment {
    Sequence sequence;
    SnapshotPtr snapshot;
  };

  explicit AlignmentService(Payload initial)
      : active_(std::make_shared<const Snapshot>(Snapshot{0, std::move(initial)})) {}

  AlignmentService(const AlignmentService&) = delete;
  AlignmentService& operator=(const AlignmentService&) = delete;

  // Call once at ordered input acceptance. All children of a timeframe
  // carry copies of this assignment, including when their factories run later.
  Assignment accept(Sequence sequence) {
    std::lock_guard lock(mutex_);
    if (lastAccepted_ && sequence <= *lastAccepted_) {
      throw std::invalid_argument("Alignment input sequence must increase");
    }
    if (pending_ && sequence >= pending_->sequence) {
      active_ = std::move(pending_->snapshot);
      pending_.reset();
    }
    lastAccepted_ = sequence;
    return {sequence, active_};
  }

  // The caller must validate the complete candidate before scheduling it.
  // Only one transition may await its input boundary.
  bool schedule(Version parent, Version version, Sequence firstSequence,
                Payload correction) {
    std::lock_guard lock(mutex_);
    if (pending_ || parent != active_->version || version <= parent ||
        (lastAccepted_ && firstSequence <= *lastAccepted_)) {
      return false;
    }
    pending_ = Assignment{
        firstSequence,
        std::make_shared<const Snapshot>(Snapshot{version, std::move(correction)})};
    return true;
  }

private:
  std::mutex mutex_;
  SnapshotPtr active_;
  std::optional<Sequence> lastAccepted_;
  std::optional<Assignment> pending_;
};

} // namespace telescope
