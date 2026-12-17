#include "MosaixTimeframeSerialization.h"

#include "MosaixTimeframe_generated.h"

#include <flatbuffers/flatbuffers.h>
#include <flatbuffers/verifier.h>

#include <stdexcept>

namespace eic::telescope::streaming {
namespace {

static_assert(sizeof(mosaix_fb::Hit) == 12);

void validateHit(const MosaixHit& hit) {
  if (hit.layer > 5 || hit.tile > 11 || hit.column > 155 || hit.row > 443) {
    throw std::runtime_error("MOSAIX hit coordinate out of range");
  }
}

} // namespace

std::vector<std::uint8_t> serializeMosaixCommonTimeframe(
    const MosaixTimeframe& timeframe) {
  std::vector<mosaix_fb::Hit> hits;
  hits.reserve(timeframe.hits.size());
  for (const auto& hit : timeframe.hits) {
    validateHit(hit);
    hits.emplace_back(hit.layer, hit.tile, hit.column, hit.row, hit.window);
  }

  flatbuffers::FlatBufferBuilder builder;
  const auto entries = builder.CreateVectorOfStructs(hits);
  const auto root = mosaix_fb::CreateTimeframe(builder, timeframe.timeframeId, entries);
  mosaix_fb::FinishTimeframeBuffer(builder, root);
  return {builder.GetBufferPointer(), builder.GetBufferPointer() + builder.GetSize()};
}

MosaixTimeframe deserializeMosaixCommonTimeframe(
    std::span<const std::uint8_t> bytes) {
  flatbuffers::Verifier verifier(bytes.data(), bytes.size());
  if (!mosaix_fb::VerifyTimeframeBuffer(verifier)) {
    throw std::runtime_error("invalid MOSAIX FlatBuffer");
  }
  const auto* root = mosaix_fb::GetTimeframe(bytes.data());
  const auto id = root->timeframe_id();
  if (!id) {
    throw std::runtime_error("missing MOSAIX timeframe ID");
  }
  MosaixTimeframe result{*id, {}};
  result.hits.reserve(root->hits()->size());
  for (const auto* entry : *root->hits()) {
    MosaixHit hit{entry->layer(), entry->tile(), entry->column(), entry->row(),
                  entry->window()};
    validateHit(hit);
    result.hits.push_back(hit);
  }
  return result;
}

} // namespace eic::telescope::streaming
