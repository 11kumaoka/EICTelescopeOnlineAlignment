#include "../alignment/AlignmentService.h"

#include <memory>
#include <stdexcept>

namespace {
using Service = telescope::AlignmentService<double>;

void require(bool condition, const char* message) {
  if (!condition) {
    throw std::runtime_error(message);
  }
}

void requireRejected(Service& service, Service::Sequence sequence) {
  try {
    service.accept(sequence);
  } catch (const std::invalid_argument&) {
    return;
  }
  throw std::runtime_error("Repeated or descending input sequence accepted");
}

void continuousUpdates() {
  Service service(0.0);
  const auto first = service.accept(10);
  require(first.snapshot->version == 0, "Initial version must be zero");
  require(!service.schedule(0, 1, 10, 0.25), "Accepted boundary reused");
  require(service.schedule(0, 1, 13, 0.25), "First update rejected");
  require(!service.schedule(0, 1, 13, 0.25), "Duplicate candidate accepted");
  require(service.accept(12).snapshot == first.snapshot, "Switched early");
  requireRejected(service, 11);
  requireRejected(service, 12);
  const auto second = service.accept(14);
  require(second.snapshot->version == 1 && second.snapshot->correction == 0.25,
          "Pending update lost after rejected input or skipped boundary");
  require(!service.schedule(0, 2, 15, 0.5), "Stale parent accepted");
  require(!service.schedule(1, 1, 15, 0.5), "Reused version accepted");
  require(service.schedule(1, 2, 16, 0.5), "Second update rejected");
  require(service.accept(15).snapshot == second.snapshot, "Second update switched early");
  const auto third = service.accept(16);
  require(third.snapshot->version == 2 && third.snapshot->correction == 0.5,
          "Second update did not switch at its boundary");
}

void snapshotLifetime() {
  Service service(0.0);
  std::weak_ptr<const Service::Snapshot> old;
  {
    const auto child = [&] {
      const auto parent = service.accept(20);
      old = parent.snapshot;
      return parent;
    }();
    require(service.schedule(0, 1, 21, 0.25), "Lifetime test update rejected");
    require(service.accept(21).snapshot->version == 1, "Lifetime test failed to switch");
    require(!old.expired() && old.use_count() == 1, "Child must own the only old reference");
    require(child.sequence == 20 && child.snapshot->version == 0 &&
                child.snapshot->correction == 0.0,
            "Child lost its original assignment");
  }
  require(old.expired(), "Old snapshot outlived the last child");
}
} // namespace

int main() {
  continuousUpdates();
  snapshotLifetime();
}
