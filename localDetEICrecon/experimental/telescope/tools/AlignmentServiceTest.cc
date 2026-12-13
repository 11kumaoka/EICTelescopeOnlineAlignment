#include "../alignment/AlignmentService.h"

#include <memory>
#include <stdexcept>

namespace {
void require(bool condition) {
  if (!condition) {
    throw std::runtime_error("AlignmentService invariant failed");
  }
}
}

int main() {
  telescope::AlignmentService<double> service(0.0);
  auto first = service.accept(10);
  std::weak_ptr<const telescope::AlignmentService<double>::Snapshot> old = first.snapshot;
  require(!service.schedule(0, 1, 10, 0.25));
  require(service.schedule(0, 1, 13, 0.25));
  require(!service.schedule(0, 1, 13, 0.25));
  require(service.accept(12).snapshot == first.snapshot);
  const auto boundary = service.accept(13);
  require(boundary.snapshot->version == 1 && boundary.snapshot->correction == 0.25);
  const auto delayedChild = first;
  require(delayedChild.sequence == 10 && delayedChild.snapshot->correction == 0.0);
  require(!service.schedule(0, 2, 14, 0.5));
  require(!service.schedule(1, 1, 14, 0.5));
  require(service.accept(14).snapshot == boundary.snapshot);
  try {
    service.accept(14);
    return 1;
  } catch (const std::invalid_argument&) {
    require(!old.expired());
  }
  return 0;
}
