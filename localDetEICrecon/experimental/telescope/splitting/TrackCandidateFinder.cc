#include "TrackCandidateFinder.h"

#include <algorithm>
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
                                       const Config& cfg, bool forward) {
  std::set<std::vector<size_t>> paths;
  std::vector<double> maxWindowWidth(cfg.nLayers,0.);
  for(size_t layer=0;layer<cfg.nLayers;++layer)
    for(const auto* hit:hitsByLayer[layer])
      maxWindowWidth[layer]=std::max(maxWindowWidth[layer],hit->windowEnd-hit->windowStart);
  const int step = forward ? 1 : -1;
  const int first = forward ? 0 : int(cfg.nLayers)-1;
  for (int layer=first; layer>=0 && layer<int(cfg.nLayers); layer+=step) {
    for (const auto* anchor : hitsByLayer[layer]) {
      Path path{anchor};
      for (int next=layer+step; next>=0 && next<int(cfg.nLayers); next+=step) {
        const Hit* best=nullptr;
        double bestDist=std::numeric_limits<double>::infinity();
        // Hits sorted by window start; restrict to time neighborhood before
        // computing the geometric residual.
        const auto& layerHits = hitsByLayer[next];
        const double span=double(cfg.searchWindowRange)*std::max(
            maxWindowWidth[next],anchor->windowEnd-anchor->windowStart)+1e-6;
        const auto lower=std::lower_bound(layerHits.begin(),layerHits.end(),
          anchor->windowStart-span,
          [](const Hit* hit,double t){return hit->windowStart<t;});
        for(auto it=lower;it!=layerHits.end() && (*it)->windowStart<=anchor->windowStart+span;++it) {
          const auto* hit=*it;
          if (!timeCompatible(*anchor,*hit,cfg)) continue;
          const auto d=distance(path,*hit,cfg);
          if (std::isfinite(d) && (d<bestDist || (d==bestDist && best && hit->hitId<best->hitId))) {
            best=hit; bestDist=d;
          }
        }
        if(best) path.push_back(best);
      }
      if(path.size()>=cfg.minTrackHits) paths.insert(ids(path));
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
} // namespace

TrackCandidateFinder::PhysicsEventMap TrackCandidateFinder::find(const std::vector<Hit>& hits,
                                                                 const ConfigT& cfg) {
  if(cfg.nLayers<3 || cfg.nLayers>64 || cfg.minTrackHits<3 || cfg.minTrackHits>cfg.nLayers ||
     cfg.minCommonHits<3 || cfg.minCommonHits>cfg.nLayers ||
     !std::isfinite(cfg.timeResolution_MOSAIX) || cfg.timeResolution_MOSAIX<=0 ||
     !std::isfinite(cfg.maxInitialSlope) || cfg.maxInitialSlope<0 ||
     !std::isfinite(cfg.maxResidual) || cfg.maxResidual<=0)
    throw std::invalid_argument("invalid MOSAIX splitting configuration");
  std::vector<std::vector<const Hit*>> hitsByLayer(cfg.nLayers);
  std::unordered_map<size_t,const Hit*> byId;
  for(const auto& hit:hits) {
    if(hit.layer>=cfg.nLayers || !std::isfinite(hit.x) || !std::isfinite(hit.y) ||
       !std::isfinite(hit.z) || !std::isfinite(hit.windowStart) || !std::isfinite(hit.windowEnd) ||
       hit.windowEnd<=hit.windowStart || !byId.emplace(hit.hitId,&hit).second)
      throw std::invalid_argument("invalid or repeated MOSAIX hit identity/coordinate/window");
    hitsByLayer[hit.layer].push_back(&hit);
  }
  for(auto& layer:hitsByLayer)
    std::sort(layer.begin(),layer.end(),[](const Hit* a,const Hit* b){
      return std::tie(a->windowStart,a->hitId)<std::tie(b->windowStart,b->hitId);
    });
  const auto forward=search(hitsByLayer,cfg,true);
  const auto backward=search(hitsByLayer,cfg,false);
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
      const bool timeOK=std::any_of(c.commonHitIds.begin(),c.commonHitIds.end(),[&](size_t anchor){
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
