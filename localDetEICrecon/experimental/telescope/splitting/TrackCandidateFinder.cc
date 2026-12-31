#include "TrackCandidateFinder.h"

#include <algorithm>
#include <bit>
#include <cstdint>
#include <cmath>
#include <iterator>
#include <limits>
#include <map>
#include <set>
#include <stdexcept>
#include <tuple>
#include <unordered_map>

namespace eicrecon::telescope::splitting {
namespace {
using Hit = TrackCandidateFinder::Hit;
using Config = TrackCandidateFinder::ConfigT;
using Candidate = TrackCandidateFinder::TrackCandidate;
using Path = std::vector<const Hit*>;

auto validate(const std::vector<Hit>& hits, const Config& cfg) {
  if(cfg.nLayers<3 || cfg.nLayers>64 || cfg.minTrackHits<3 || cfg.minTrackHits>cfg.nLayers ||
     cfg.minCommonHits<3 || cfg.minCommonHits>cfg.nLayers ||
     !std::isfinite(cfg.timeResolution_MOSAIX) || cfg.timeResolution_MOSAIX<=0 ||
     !std::isfinite(cfg.maxInitialSlope) || cfg.maxInitialSlope<0 ||
     !std::isfinite(cfg.maxResidual) || cfg.maxResidual<=0)
    throw std::invalid_argument("invalid MOSAIX splitting configuration");
  std::unordered_map<size_t,const Hit*> byId;
  for(const auto& hit:hits) {
    if(hit.layer>=cfg.nLayers || !std::isfinite(hit.x) || !std::isfinite(hit.y) ||
       !std::isfinite(hit.z) || !std::isfinite(hit.windowStart) || !std::isfinite(hit.windowEnd) ||
       hit.windowEnd<=hit.windowStart || !byId.emplace(hit.hitId,&hit).second)
      throw std::invalid_argument("invalid or repeated MOSAIX hit identity/coordinate/window");
  }
  return byId;
}

bool timeCompatible(const Hit& a, const Hit& b, const Config& cfg) {
  // Fixed anchor: do not permit a walk through successive neighboring windows.
  // Board times may have different phases on different planes.
  const double width = std::max(a.windowEnd-a.windowStart, b.windowEnd-b.windowStart);
  return std::abs(a.windowStart-b.windowStart) <= double(cfg.searchWindowRange)*width + 1e-6;
}

double distance(const Path& path, const Hit& hit, const Config& cfg) {
  const auto& last = *path.back();
  const double dx = hit.x-last.x;
  if (std::abs(dx) < 1e-9) return std::numeric_limits<double>::infinity();
  if (path.size() == 1) {
    const auto d = std::hypot(hit.y-last.y, hit.z-last.z);
    return d <= cfg.maxInitialSlope*std::abs(dx) + cfg.maxResidual
      ? d : std::numeric_limits<double>::infinity();
  }
  const auto& first = *path.front();
  const double span = last.x-first.x;
  if (std::abs(span) < 1e-9) return std::numeric_limits<double>::infinity();
  const auto dy = hit.y-(last.y+dx*(last.y-first.y)/span);
  const auto dz = hit.z-(last.z+dx*(last.z-first.z)/span);
  const auto d = std::hypot(dy,dz);
  return d <= cfg.maxResidual ? d : std::numeric_limits<double>::infinity();
}

std::vector<size_t> ids(const Path& path) {
  std::vector<size_t> r;
  for (const auto* hit : path) r.push_back(hit->hitId);
  std::sort(r.begin(),r.end());
  return r;
}
std::vector<size_t> intersection(const std::vector<size_t>& a, const std::vector<size_t>& b) {
  std::vector<size_t> r;
  std::set_intersection(a.begin(),a.end(),b.begin(),b.end(),std::back_inserter(r));
  return r;
}

std::vector<std::vector<size_t>> search(const std::vector<std::vector<const Hit*>>& hitsByLayer,
                                       const Config& cfg, bool forward, bool spatialOnly,
                                       bool secondChoice) {
  std::set<std::vector<size_t>> paths;
  std::vector<double> maxWindowWidth(cfg.nLayers,0.);
  for(size_t layer=0;layer<cfg.nLayers;++layer)
    for(const auto* hit:hitsByLayer[layer])
      maxWindowWidth[layer]=std::max(maxWindowWidth[layer],hit->windowEnd-hit->windowStart);
  const int step = forward ? 1 : -1;
  const int first = forward ? 0 : int(cfg.nLayers)-1;
  for (int layer=first; layer>=0 && layer<int(cfg.nLayers); layer+=step) {
    for (const auto* anchor : hitsByLayer[layer]) {
      auto extend = [&](bool alternative) {
        Path path{anchor};
        for (int next=layer+step; next>=0 && next<int(cfg.nLayers); next+=step) {
          const Hit* best=nullptr;
          const Hit* runnerUp=nullptr;
          double runnerUpDist=std::numeric_limits<double>::infinity();
          double bestDist=std::numeric_limits<double>::infinity();
          // Hits sorted by window start; restrict to time neighborhood before
          // computing the geometric residual.
          const auto& layerHits = hitsByLayer[next];
          const double span=spatialOnly ? std::numeric_limits<double>::infinity() : double(cfg.searchWindowRange)*std::max(
              maxWindowWidth[next],anchor->windowEnd-anchor->windowStart)+1e-6;
          const auto lower=std::lower_bound(layerHits.begin(),layerHits.end(),
            anchor->windowStart-span,
            [](const Hit* hit,double t){return hit->windowStart<t;});
          for(auto it=lower;it!=layerHits.end() && (*it)->windowStart<=anchor->windowStart+span;++it) {
            const auto* hit=*it;
            if (!spatialOnly && !timeCompatible(*anchor,*hit,cfg)) continue;
            const auto d=distance(path,*hit,cfg);
            if (!std::isfinite(d)) continue;
            if (!best || std::tie(d,hit->hitId)<std::tie(bestDist,best->hitId)) {
              runnerUp=best; runnerUpDist=bestDist;
              best=hit; bestDist=d;
            } else if (!runnerUp || std::tie(d,hit->hitId)<std::tie(runnerUpDist,runnerUp->hitId)) {
              runnerUp=hit; runnerUpDist=d;
            }
          }
          if (alternative && path.size()==1 && best) {
            if (!runnerUp) return;
            best=runnerUp;
          }
          if(best) path.push_back(best);
        }
        if(path.size()>=cfg.minTrackHits) paths.insert(ids(path));
      };
      extend(false);
      if (secondChoice) extend(true);
    }
  }
  return {paths.begin(),paths.end()};
}

// Score the common core using least-squares straight-line residual in Y/Z.
double residual(const std::vector<size_t>& ids,const std::unordered_map<size_t,const Hit*>& hits) {
  double x=0,y=0,z=0;
  for(auto id:ids) {const auto& h=*hits.at(id); x+=h.x; y+=h.y; z+=h.z;}
  x/=ids.size(); y/=ids.size(); z/=ids.size();
  double xx=0,xy=0,xz=0;
  for(auto id:ids) {const auto& h=*hits.at(id); xx+=(h.x-x)*(h.x-x); xy+=(h.x-x)*(h.y-y); xz+=(h.x-x)*(h.z-z);}
  if(xx<=0.) return std::numeric_limits<double>::infinity();
  double sum=0;
  for(auto id:ids) {const auto& h=*hits.at(id); const auto dy=h.y-y-xy/xx*(h.x-x); const auto dz=h.z-z-xz/xx*(h.x-x); sum+=dy*dy+dz*dz;}
  return std::sqrt(sum/ids.size());
}
// A line through one hit on each outer layer must have support on every
// intermediate layer. Y is deliberately unconstrained. Do not discard the
// other hits: the test accepts a time region, not a particular track.
bool compatibleZ(const Path& hits, double tolerance) {
  std::map<size_t, Path> planes;
  for (const auto* h : hits) planes[h->layer].push_back(h);
  for (const auto* a : planes.begin()->second) {
    for (const auto* b : planes.rbegin()->second) {
      if (std::abs(b->x - a->x) < 1e-9) continue;
      const double slope = (b->z - a->z) / (b->x - a->x);
      if (std::all_of(std::next(planes.begin()), std::prev(planes.end()), [&](const auto& plane) {
            return std::any_of(plane.second.begin(), plane.second.end(), [&](const Hit* h) {
              return std::abs(h->z - a->z - slope * (h->x - a->x)) <= tolerance;
            });
          })) return true;
    }
  }
  return false;
}
} // namespace

TrackCandidateFinder::PhysicsEventMap TrackCandidateFinder::findTimeClusters(
    const std::vector<Hit>& hits, const ConfigT& cfg) {
  validate(hits, cfg);
  if (!std::isfinite(cfg.searchTimeNs) || cfg.searchTimeNs <= 0 ||
      cfg.recoveryMinLayers < 3 || cfg.recoveryMinLayers > cfg.minCoincidentLayers ||
      cfg.minCoincidentLayers > cfg.nLayers || !std::isfinite(cfg.recoveryMaxResidualZ) ||
      cfg.recoveryMaxResidualZ <= 0)
    throw std::invalid_argument("invalid MOSAIX time clustering configuration");

  Path ordered;
  ordered.reserve(hits.size());
  for (const auto& h : hits) ordered.push_back(&h);
  std::sort(ordered.begin(), ordered.end(), [](const Hit* a, const Hit* b) {
    return std::tie(a->windowStart, a->hitId) < std::tie(b->windowStart, b->hitId);
  });

  // Equal start times give identical windows. Slide both boundaries once
  // over the parent, keeping only indices (not a hit list per anchor).
  struct Peak {
    size_t anchor, begin, end, layers, centralLayers, multiplicity;
  };
  std::vector<Peak> peaks;
  std::vector<size_t> counts(cfg.nLayers);
  size_t begin = 0, end = 0, distinct = 0;
  for (size_t i = 0; i < ordered.size();) {
    const auto t = ordered[i]->windowStart;
    while (end < ordered.size() && ordered[end]->windowStart - t <= cfg.searchTimeNs) {
      if (counts[ordered[end++]->layer]++ == 0) ++distinct;
    }
    while (t - ordered[begin]->windowStart > cfg.searchTimeNs) {
      if (--counts[ordered[begin++]->layer] == 0) --distinct;
    }
    size_t next = i;
    std::uint64_t central = 0;
    while (next < ordered.size() && ordered[next]->windowStart == t)
      central |= std::uint64_t{1} << ordered[next++]->layer;
    if (distinct >= cfg.recoveryMinLayers)
      peaks.push_back({i, begin, end, distinct, size_t(std::popcount(central)), next - i});
    i = next;
  }

  // Prefer a real multi-layer peak over a sparse hit bridging two peaks.
  // Break ties by window support, then by the earlier time (stable sort).
  auto score = [&](const Peak& p) {
    return std::tuple{p.centralLayers >= cfg.minCoincidentLayers, p.layers,
                      p.centralLayers, p.multiplicity, p.end - p.begin};
  };
  std::stable_sort(peaks.begin(), peaks.end(), [&](const Peak& a, const Peak& b) {
    return score(a) > score(b);
  });

  PhysicsEventMap events;
  std::vector<bool> used(ordered.size());
  for (const auto& peak : peaks) {
    // Suppress duplicate anchors. Shared hits belong to the stronger peak.
    // Recheck the remaining layers so a chain of overlaps cannot grow an
    // event beyond the specified half-width or reuse hits across children.
    if (used[peak.anchor]) continue;
    Path region;
    std::uint64_t mask = 0;
    for (auto i = peak.begin; i < peak.end; ++i) {
      if (used[i]) continue;
      region.push_back(ordered[i]);
      mask |= std::uint64_t{1} << ordered[i]->layer;
    }
    const size_t layers = std::popcount(mask);
    if (layers < cfg.recoveryMinLayers) continue;
    const bool recovery = layers < cfg.minCoincidentLayers;
    if (recovery && !compatibleZ(region, cfg.recoveryMaxResidualZ)) continue;
    auto& event = events.emplace_back();
    event.hitIds = ids(region);
    event.nLayers = layers;
    event.peakTimeNs = ordered[peak.anchor]->windowStart;
    event.recovered = recovery;
    std::fill(used.begin() + peak.begin, used.begin() + peak.end, true);
  }
  std::sort(events.begin(), events.end(), [](const Candidate& a, const Candidate& b) {
    return a.peakTimeNs < b.peakTimeNs;
  });
  return events;
}

TrackCandidateFinder::PhysicsEventMap TrackCandidateFinder::find(const std::vector<Hit>& hits,
                                                                 const ConfigT& cfg, bool spatialOnly) {
  return findCandidates(hits, cfg, spatialOnly, false);
}

std::vector<std::vector<size_t>> TrackCandidateFinder::seedPaths(
    const std::vector<Hit>& hits, const ConfigT& cfg, bool recover) {
  std::vector<std::vector<size_t>> seeds;
  std::vector<std::vector<size_t>> deferred;
  std::set<std::vector<size_t>> seen;
  const size_t fullLength = cfg.trackingLayers ? cfg.trackingLayers : cfg.nLayers;
  if (fullLength > cfg.nLayers)
    throw std::invalid_argument("MOSAIX tracking layer count exceeds geometry");
  const size_t minAlternative = cfg.shortSeeds ? 4 : fullLength;
  auto collect = [&](const ConfigT& pass, bool secondChoice) {
    // Deduplicate independently in each search. Replacing the original
    // search would lose good paths during the shared-core suppression.
    for (const auto& candidate : findCandidates(hits, pass, true, secondChoice)) {
      for (const auto* path : {&candidate.forwardHitIds, &candidate.backwardHitIds}) {
        if (secondChoice && path->size()<minAlternative) continue;
        // A short alternative at the preferred radius can be an original
        // seed at full radius. Let all original paths claim their IDs first.
        if (secondChoice && path->size()<fullLength) {
          deferred.push_back(*path);
          continue;
        }
        if (seen.insert(*path).second) seeds.push_back(*path);
      }
    }
  };
  auto searchRadius = [&](const ConfigT& pass) {
    collect(pass, false);
    if (recover && fullLength>=4 && hits.size()>=minAlternative) collect(pass, true);
  };
  if (cfg.preferredSeedResidual != 0.) {
    if (!(cfg.preferredSeedResidual > 0. && cfg.preferredSeedResidual < cfg.maxResidual))
      throw std::invalid_argument("Invalid preferred MOSAIX seed radius");
    auto preferred = cfg;
    preferred.maxResidual = cfg.preferredSeedResidual;
    searchRadius(preferred);
  }
  searchRadius(cfg);
  for (auto& path : deferred)
    if (seen.insert(path).second) seeds.push_back(std::move(path));
  return seeds;
}

TrackCandidateFinder::PhysicsEventMap TrackCandidateFinder::findCandidates(
    const std::vector<Hit>& hits, const ConfigT& cfg, bool spatialOnly, bool secondChoice) {
  const auto byId = validate(hits, cfg);
  std::vector<Path> hitsByLayer(cfg.nLayers);
  for (const auto& hit : hits) hitsByLayer[hit.layer].push_back(&hit);
  for(auto& layer:hitsByLayer)
    std::sort(layer.begin(),layer.end(),[](const Hit* a,const Hit* b){
      return std::tie(a->windowStart,a->hitId)<std::tie(b->windowStart,b->hitId);
    });
  const auto forward=search(hitsByLayer,cfg,true,spatialOnly,secondChoice);
  const auto backward=search(hitsByLayer,cfg,false,spatialOnly,secondChoice);
  std::unordered_map<size_t,std::vector<size_t>> backIndex;
  for(size_t i=0;i<backward.size();++i) for(auto id:backward[i]) backIndex[id].push_back(i);
  PhysicsEventMap candidates;
  for(const auto& f:forward) {
    std::map<size_t,size_t> counts;
    for(auto id:f) for(auto bi:backIndex[id]) ++counts[bi];
    for(const auto& [bi,count]:counts) {
      if(count<cfg.minCommonHits) continue; // path has at most one hit per layer
      const auto& b=backward[bi];
      Candidate c;
      c.forwardHitIds=f; c.backwardHitIds=b; c.commonHitIds=intersection(f,b);
      std::set_union(f.begin(),f.end(),b.begin(),b.end(),std::back_inserter(c.hitIds));
      std::set<size_t> layers;
      for(auto id:c.hitIds) layers.insert(byId.at(id)->layer);
      c.nLayers=layers.size();
      c.residual=residual(c.commonHitIds,byId);
      // Require a single time neighborhood centered on a shared hit.
      const bool timeOK=spatialOnly || std::any_of(c.commonHitIds.begin(),c.commonHitIds.end(),[&](size_t anchor){
          return std::all_of(c.hitIds.begin(),c.hitIds.end(),[&](size_t id){
              return timeCompatible(*byId.at(anchor),*byId.at(id),cfg);
          });
      });
      if(timeOK && c.nLayers>=cfg.minTrackHits && c.residual<=cfg.maxResidual)
        candidates.push_back(std::move(c));
    }
  }
  std::sort(candidates.begin(),candidates.end(),[](const Candidate& a,const Candidate& b){
    if(a.commonHitIds.size()!=b.commonHitIds.size()) return a.commonHitIds.size()>b.commonHitIds.size();
    if(a.nLayers!=b.nLayers) return a.nLayers>b.nLayers;
    const auto aSpan=a.forwardHitIds.size()+a.backwardHitIds.size();
    const auto bSpan=b.forwardHitIds.size()+b.backwardHitIds.size();
    if(aSpan!=bSpan) return aSpan>bSpan;
    if(a.residual!=b.residual) return a.residual<b.residual;
    return std::tie(a.hitIds,a.forwardHitIds,a.backwardHitIds)<std::tie(b.hitIds,b.forwardHitIds,b.backwardHitIds);
  });
  PhysicsEventMap result;
  for(auto& c:candidates) {
    // Suppress duplicate candidates with the same >=3-layer shared core.
    // Do not silently resolve ambiguity between tracks sharing only 1-2 layers.
    bool duplicate=false;
    for(const auto& prev:result) {
      // A directional path can only be published once. A wholly contained
      // pair adds no hits, even when its shorter paths have a different core.
      if(c.forwardHitIds==prev.forwardHitIds || c.backwardHitIds==prev.backwardHitIds ||
         std::includes(prev.hitIds.begin(),prev.hitIds.end(),c.hitIds.begin(),c.hitIds.end())) {
        duplicate=true; break;
      }
      std::set<size_t> commonLayers;
      for(auto id:intersection(c.commonHitIds,prev.commonHitIds)) commonLayers.insert(byId.at(id)->layer);
      if(commonLayers.size()>=cfg.minCommonHits) {duplicate=true; break;}
    }
    if(!duplicate) result.push_back(std::move(c));
  }
  return result;
}
} // namespace eicrecon::telescope::splitting
