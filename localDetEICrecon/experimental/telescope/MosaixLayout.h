#pragma once

#include "../../../streaming/serialization/include/MosaixLayers.h"

// Keep the physical layer count separate from the per-run tracking mask.
// The splitter registers this parameter. Other plugins may run independently.
namespace mosaix_layers {
inline constexpr auto parameter = "MosaixSplitting:layerCount";

template <class Parameters>
unsigned configured(Parameters* manager) {
  return manager->Exists(parameter)
      ? checkedCount(manager->template GetParameterValue<unsigned>(parameter))
      : legacyCount;
}
} // namespace mosaix_layers
