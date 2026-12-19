#pragma once

namespace eic::telescope::streaming::transport {

// enqueue blocks for capacity and returns false on shutdown. Never undo an
// accepted item on reply failure: the worker appends the error behind it.
template<class Enqueue, class Ack, class Record>
bool commitMosaixData(Enqueue enqueue, Ack ack, Record record) {
  if (!enqueue()) return false;
  record("queued");
  record("accepted");
  try {
    ack();
  } catch (...) {
    record("ack_failed");
    throw;
  }
  record("ack");
  return true;
}

} // namespace eic::telescope::streaming::transport
