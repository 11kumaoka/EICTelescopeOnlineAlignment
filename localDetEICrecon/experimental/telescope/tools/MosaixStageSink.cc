// Validation-only MXTF sink using the same acknowledged stream as EICrecon.
#include "MosaixZmqTransport.h"
#include <iostream>

int main() {
  using namespace eic::telescope::streaming::transport;
  MosaixZmqReceiver receiver("tcp://127.0.0.1:*");
  std::cout << receiver.boundEndpoint() << std::endl;
  std::uint64_t frames = 0, hits = 0;
  while (auto tf = receiver.receiveNext().timeframe) {
    if (tf->timeframeId != frames++) return 1;
    hits += tf->hits.size();
  }
  std::cout << frames << ' ' << hits << std::endl;
}
