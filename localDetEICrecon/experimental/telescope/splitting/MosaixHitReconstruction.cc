#include "MosaixHitReconstruction.h"
#include "MosaixCellID.h"

#include <algorithms/geo.h>
#include <DDRec/CellIDPositionConverter.h>
#include <Evaluator/DD4hepUnits.h>
#include <array>
#include <map>
#include <numeric>
#include <stdexcept>
#include <tuple>

namespace eicrecon::telescope::splitting {
namespace {
using Info = MosaixHitReconstruction::Info;

// MOSAIX extension: never infer a window from a rounded or saturated timestamp.
// Keep late data separate so the Unfolder's inclusion policy still applies.
auto windowKey(const Info::Hit& hit) {
  const auto& w = hit.nominal;
  const auto start = w ? w->startSeconds : hit.start;
  const auto end = w ? w->durationSeconds : hit.end.value_or(Info::Tick{});
  return std::tuple{hit.late, hit.closed, hit.end.has_value(), w.has_value(),
                    w ? w->absoluteWindow : std::nullopt, w ? w->relativeWindow : 0,
                    start.numerator, start.denominator, end.numerator, end.denominator};
}

// MOSAIX extension: use the LGADHitClustering union-find approach, with
// exact integer pixel addresses instead of a distance or charge threshold.
struct Components {
  std::vector<size_t> parent, size;
  explicit Components(size_t n) : parent(n), size(n, 1) {
    std::iota(parent.begin(), parent.end(), 0);
  }
  size_t find(size_t i) {
    while (parent[i] != i) {
      parent[i] = parent[parent[i]];
      i = parent[i];
    }
    return i;
  }
  void join(size_t i, size_t j) {
    i = find(i);
    j = find(j);
    if (i == j) return;
    if (size[i] < size[j]) std::swap(i, j);
    parent[j] = i;
    size[i] += size[j];
  }
};
} // namespace

void MosaixHitReconstruction::process(const Input& input, const Output& output,
                                     const Info& tf, MosaixClusterLinks& links) const {
  const auto [raw_hits] = input;
  auto [rec_hits] = output;
  const auto n = raw_hits->size();
  if (tf.hits.size() != n) throw std::runtime_error("MOSAIX window count mismatch");

  // MOSAIX extension: group within one sensor and one parent TF. Signed
  // neighbors prevent wrapping at column/row boundaries.
  Components groups(n);
  using Pixel = std::pair<int, int>;
  using Window = decltype(windowKey(Info::Hit{}));
  std::map<std::tuple<unsigned, unsigned, Window>, std::map<Pixel, size_t>> sensors;
  std::vector<bool> distinct(n);
  for (size_t i = 0; i < n; ++i) {
    const auto id = raw_hits->at(i).getCellID();
    const auto& hit = tf.hits[i];
    const unsigned tile = ((id >> 23) & 15) - 1;
    const int x = (id >> 32) & 255, y = (id >> 40) & 511;
    if (eic::telescope::streaming::mosaixCellID(hit.layer, tile, x, y) != id)
      throw std::runtime_error("MOSAIX sensor or pixel mismatch");
    auto& cells = sensors[{hit.layer, tile, windowKey(hit)}];
    auto [it, fresh] = cells.emplace(Pixel{x, y}, i);
    distinct[i] = fresh;
    if (!fresh) {
      groups.join(i, it->second);
      continue;
    }
    for (int dx = -1; dx <= 1; ++dx)
      for (int dy = -1; dy <= 1; ++dy) {
        if (!dx && !dy) continue;
        auto neighbor = cells.find({x + dx, y + dy});
        if (neighbor != cells.end()) groups.join(i, neighbor->second);
      }
  }

  // MOSAIX extension: obtain the same DD4hep pixel centers as the SVT
  // algorithm. Never silently shift RawHit indices if a conversion failed.
  edm4eic::TrackerHitCollection pixels;
  TrackerHitReconstruction::process(input, {&pixels});
  if (pixels.size() != n) throw std::runtime_error("Missing MOSAIX pixel geometry");
  std::vector<size_t> index(n, n);
  for (size_t i = 0; i < n; ++i) {
    auto& slot = index[groups.find(i)];
    if (slot == n) {
      slot = links.members.size();
      links.members.emplace_back();
    }
    links.members[slot].push_back(i);
  }
  const auto converter = algorithms::GeoSvc::instance().cellIDPositionConverter();
  links.centroidsMM.reserve(links.members.size());
  for (const auto& members : links.members) {
    // First input is the deterministic representative for surface lookup,
    // window, covariance and the standard EDM relation. Count each pixel
    // center once even when the readout repeats a RawHit. No charge weights.
    auto rec = pixels.at(members.front()).clone();
    std::array<double, 3> center{};
    size_t count = 0;
    for (const auto i : members) {
      if (!distinct[i]) continue;
      const auto p = converter->position(raw_hits->at(i).getCellID());
      center[0] += p.x() / dd4hep::mm;
      center[1] += p.y() / dd4hep::mm;
      center[2] += p.z() / dd4hep::mm;
      ++count;
    }
    for (auto& coordinate : center) coordinate /= count;
    links.centroidsMM.push_back(center);
    rec.setPosition({float(center[0]), float(center[1]), float(center[2])});
    rec_hits->push_back(rec);
  }
}
} // namespace eicrecon::telescope::splitting
