#pragma once

#include <cstddef>

namespace eicrecon::telescope::splitting {

struct MosaixTimeframeSelection {
  enum class Reason { None, MaxRawHitsExceeded };
  bool accepted;
  std::size_t nRawHits;
  Reason reason;
};

inline constexpr char selectionTag[] = "MosaixTimeframeSelection";

} // namespace eicrecon::telescope::splitting
