#include "MosaixTimeframeConversion.h"

#include "MosaixCellID.h"
#include "MosaixTimeframeSerialization.h"

#include <edm4eic/RawTrackerHitCollection.h>
#include <edm4hep/EventHeaderCollection.h>
#include <nlohmann/json.hpp>

#include <limits>
#include <stdexcept>
#include <utility>

namespace eic::telescope::streaming {

ConvertedMosaixTimeframe convertMosaixTimeframe(
    std::span<const std::uint8_t> bytes, const MosaixConversionOptions& options) {
  return convertMosaixTimeframe(deserializeMosaixCommonTimeframe(bytes), options);
}

void validateMosaixConversionOptions(const MosaixConversionOptions& options) {
  constexpr auto maxWindow = std::numeric_limits<std::uint32_t>::max();
  if (!options.integrationWindowPs ||
      options.integrationWindowPs > std::numeric_limits<std::uint64_t>::max() / maxWindow)
    throw std::runtime_error("invalid MOSAIX integration window width in ps");
}

ConvertedMosaixTimeframe convertMosaixTimeframe(
    const MosaixTimeframe& input, const MosaixConversionOptions& options) {
  validateMosaixConversionOptions(options);
  constexpr std::uint64_t psPerSecond = 1'000'000'000'000ULL;
  ConvertedMosaixTimeframe result;
  if (!input.activeLayerMask || input.activeLayerMask > mosaix_layers::maxMask)
    throw std::runtime_error("invalid MOSAIX active layer mask");
  result.info.index = input.timeframeId;
  result.info.activeLayerMask = input.activeLayerMask;
  result.info.timeBasis = MosaixTimeframeInfo::TimeBasis::TfRelativeWindow;
  result.info.hits.reserve(input.hits.size());

  edm4hep::EventHeaderCollection headers;
  auto header = headers.create();
  header.setEventNumber(input.timeframeId);
  header.setRunNumber(options.runNumber);
  header.setTimeStamp(0);
  header.setWeight(1.);
  result.frame.put(std::move(headers), "EventHeader");

  edm4eic::RawTrackerHitCollection hits;
  for (const auto& source : input.hits) {
    if (source.layer >= mosaix_layers::maxCount || !(input.activeLayerMask & (1u << source.layer)))
      throw std::runtime_error("MOSAIX hit outside active layer mask");
    const auto startPs = std::uint64_t(source.window) * options.integrationWindowPs;
    auto hit = hits.create();
    hit.setCellID(mosaixCellID(source.layer, source.tile, source.column, source.row));
    hit.setCharge(1);
    hit.setTimeStamp(startPs > std::numeric_limits<std::int32_t>::max()
                         ? std::numeric_limits<std::int32_t>::min()
                         : static_cast<std::int32_t>(startPs));
    const MosaixTimeframeInfo::NominalWindow nominal{
        std::nullopt, source.window, {startPs, psPerSecond},
        {options.integrationWindowPs, psPerSecond}};
    result.info.hits.push_back(
        {source.layer, std::nullopt, {0, 0}, std::nullopt, false, false, nominal});
  }
  result.frame.put(std::move(hits), "MosaixRawHits");
  nlohmann::json audit = {
      {"schema", "mosaix-common-tf-v1"}, {"time_basis", "tf_relative_window"},
      {"timeframe_id", input.timeframeId}, {"integration_window_ps", options.integrationWindowPs}};
  if (input.activeLayerMask != mosaix_layers::legacyMask)
    audit["active_layer_mask"] = input.activeLayerMask;
  result.frame.putParameter("MosaixTimeframe", audit.dump());
  return result;
}

} // namespace eic::telescope::streaming
