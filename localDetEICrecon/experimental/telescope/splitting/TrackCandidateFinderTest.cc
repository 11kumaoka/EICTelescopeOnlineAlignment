#include "TrackCandidateFinder.h"
#include "MosaixRecovery.h"
#include "../algorithms/tracking/MosaixCkfDiagnostics.h"
#include <algorithm>
#include <iostream>
#include <stdexcept>
#include <vector>

using Finder = eicrecon::telescope::splitting::TrackCandidateFinder;
using Hit = Finder::Hit;
void check(bool ok,const char* msg) {if(!ok) throw std::runtime_error(msg);}
Hit hit(size_t id,size_t layer,double y,double z=0.,double time=0.,double width=50000.) {
  return {id,layer,250.+50.*layer,y,z,time,time+width};
}
int main() {
  const Finder::ConfigT cfg{};
  size_t passed=0;
  auto pass=[&](const char* name){++passed;std::cout<<"PASS "<<name<<'\n';};
  {
    std::vector<Hit> h;
    for(size_t l=0;l<6;++l) h.push_back(hit(l,l,0.4*l,-0.15*l));
    auto r=Finder::find(h,cfg);
    check(r.size()==1 && r[0].hitIds.size()==6 && r[0].commonHitIds.size()==6,"one track");
    pass("six layer inclined trajectory");
  }
  {
    auto r=Finder::find({hit(0,0,0),hit(1,2,1),hit(2,5,2.5)},cfg);
    check(r.size()==1 && r[0].nLayers==3,"three layers with gaps");
    pass("exactly 3 distinct layers, missing layers allowed");
  }
  {
    auto r=Finder::find({hit(0,0,0),hit(1,0,0.02),hit(2,1,0),hit(3,1,0.02)},cfg);
    check(r.empty(),"reject multiple hits in only 2 layers");
    pass("three pixels are not three layers");
  }
  {
    std::vector<Hit> h;
    for(size_t l=0;l<6;++l) {h.push_back(hit(l,l,.3*l));h.push_back(hit(10+l,l,20+.3*l));}
    auto r=Finder::find(h,cfg);
    check(r.size()==2,"two spatially separate tracks");
    auto shuffled=h; std::reverse(shuffled.begin(),shuffled.end());
    auto s=Finder::find(shuffled,cfg);
    check(s.size()==r.size() && s[0].hitIds==r[0].hitIds && s[1].hitIds==r[1].hitIds,"input order");
    pass("two tracks, deterministic independent of input order");
  }
  {
    std::vector<Hit> h;
    for(size_t l=0;l<6;++l) {h.push_back(hit(l,l,0));h.push_back(hit(10+l,l,0,0,150000));}
    auto r=Finder::find(h,cfg);
    check(r.size()==2 && r[0].hitIds.size()==6 && r[1].hitIds.size()==6,"separated windows");
    pass("same positions in distant windows are different tracks");
  }
  {
    const auto r=Finder::find({hit(0,0,0,0,0),hit(1,1,0,0,50000),hit(2,2,0,0,0)},cfg);
    check(r.size()==1,"neighbor window");
    pass("adjacent windows");
  }
  {
    auto r=Finder::find({hit(0,0,0,0,0,25000),hit(1,1,0,0,50000,25000),hit(2,2,0,0,0,25000)},cfg);
    check(r.empty(),"actual window width not hardcoded 50us");
    pass("25 us run width respected");
  }
  {
    auto r=Finder::find({hit(0,0,0,0,0),hit(1,1,0,0,50000),hit(2,2,0,0,100000),hit(3,3,0,0,150000),hit(4,4,0,0,200000),hit(5,5,0,0,250000)},cfg);
    for(const auto& c:r) check(c.hitIds.size()<=3,"time neighborhood cannot walk");
    check(r.empty(),"no forward-backward consensus of 3");
    pass("no chaining through time");
  }
  {
    // The two directions take different layer-1 hits, while agreeing on
    // the remaining layers. Neither alternative may be silently removed.
    auto c=cfg;
    c.maxResidual=2.;
    std::vector<Hit> h{hit(0,0,0),hit(1,1,0),hit(2,1,0.4),hit(3,2,0.8),
      hit(4,3,1.2),hit(5,4,1.6),hit(6,5,2.)};
    auto r=Finder::find(h,c);
    check(r.size()==1 && r[0].hitIds.size()==7 && r[0].commonHitIds.size()==5,
          "retain alternatives and suppress wholly contained candidates");
    pass("forward/backward alternatives retained");
  }
  {
    check(Finder::find({},cfg).empty(),"empty TF");
    bool threw=false;try {Finder::find({hit(0,0,0),hit(0,1,0)},cfg);}catch(const std::invalid_argument&){threw=true;}
    check(threw,"duplicate identity rejected");
    pass("empty TF and malformed hit identity");
  }
  {
    std::vector<Hit> h;
    for (size_t l=0; l<6; ++l) {
      h.push_back(hit(l,l,0));
      h.push_back(hit(10+l,l,20));
    }
    auto events = Finder::findTimeClusters(h,cfg);
    check(events.size()==1 && events[0].hitIds.size()==12, "multi-track time region");
    check(Finder::find(h,cfg,true).size()==2, "two in-event paths");
    check(Finder::find(h,cfg).size()==2, "legacy track events");
    pass("one time cluster with two spatial tracks");
  }
  {
    auto c=cfg;
    std::vector<Hit> h{hit(5,0,0),hit(7,1,99,9),hit(9,2,-99,-9),
                       hit(11,3,99,9),hit(12,4,0,0,55000)};
    check(Finder::findTimeClusters(h,c).empty(), "50 us excludes 55 us");
    c.searchTimeNs=55000;
    auto events=Finder::findTimeClusters(h,c);
    check(events.size()==1 && !events.front().recovered && events.front().hitIds.size()==5,
          "inclusive 55 us and no spatial cut");
    c.minCoincidentLayers=6;
    check(Finder::findTimeClusters(h,c).empty(),"custom threshold");
    pass("time boundary and timing-only acceptance");
  }
  {
    std::vector<Hit> h{hit(4,0,0),hit(2,1,99,8),hit(7,3,-99,3),hit(9,5,1,5)};
    check(Finder::findTimeClusters(h,cfg).empty(),"bad Z correlation");
    h.push_back(hit(10,1,55,1.5));
    const auto r=Finder::findTimeClusters(h,cfg);
    check(r.size()==1 && r[0].recovered && r[0].hitIds.size()==5,"recovery with extra noise");
    h.erase(h.begin()+2);
    check(Finder::findTimeClusters(h,cfg).empty(),"three layers even with duplicates");
    auto c=cfg;
    c.recoveryMinLayers=3;
    check(Finder::findTimeClusters(h,c).size()==1,"custom recovery threshold");
    pass("Z recovery uses beam X, any hit per layer, no Y cut");
  }
  {
    std::vector<Hit> h;
    for (size_t l=0; l<5; ++l) {
      h.push_back(hit(l,l,0,0,0));
      h.push_back(hit(10+l,l,0,0,100000));
    }
    h.push_back(hit(30,5,0,0,50000));
    const auto r=Finder::findTimeClusters(h,cfg);
    check(r.size()==2 && r[0].peakTimeNs==0 && r[1].peakTimeNs==100000 &&
          r[0].hitIds.size()==6 && r[1].hitIds.size()==5,"no chaining or shared hit reuse");
    std::reverse(h.begin(),h.end());
    const auto reversed=Finder::findTimeClusters(h,cfg);
    check(reversed.size()==2 && reversed[0].hitIds==r[0].hitIds && reversed[1].hitIds==r[1].hitIds,
          "time ordering independent of collection order");
    pass("overlapping windows and two distinct peaks");
  }
  {
    using Recovery = eicrecon::telescope::MosaixRecovery;
    check(!Recovery::parse("").extraSeeds && !Recovery::parse("0").backward, "default baseline");
    check(Recovery::parse("1").extraSeeds && Recovery::parse("1").backward, "full recovery");
    check(Recovery::parse("seeds").extraSeeds && !Recovery::parse("seeds").backward, "seed trial");
    check(!Recovery::parse("backward").extraSeeds && Recovery::parse("backward").backward, "reverse trial");
    bool invalid = false;
    try { Recovery::parse("yes"); } catch (const std::invalid_argument&) { invalid = true; }
    check(invalid, "reject unknown trial");
    pass("Run 93 ablation controls");
  }
  {
    // Measured TF 10339 / Event 0, positions rounded to 1 µm. The reverse
    // first hop prefers #16. Keeping #17 as well restores the six-hit line.
    const double x[] = {250.,280.470,316.435,375.282,413.671,450.};
    std::vector<Hit> points;
    auto add=[&](size_t l,double y,double z,int w) {
      points.push_back({points.size(),l,x[l],y,z,w*50000.,(w+1)*50000.});
    };
    add(0,-.299,2.634,4); add(0,-4.840,-3.383,5); add(0,-6.596,-7.189,5);
    add(0,-7.052,-2.780,5); add(0,9.815,-1.656,6); add(0,.595,-3.809,6);
    add(0,-3.837,-2.156,6); add(1,-2.895,-4.329,4); add(1,2.130,-3.291,5);
    add(1,2.062,-3.207,5); add(1,2.054,-3.263,5); add(2,-2.405,-1.711,5);
    add(2,3.942,-2.690,5); add(2,3.783,-2.606,5); add(3,6.620,-1.562,5);
    add(3,6.854,-1.742,5); add(4,8.753,-1.140,5); add(4,8.481,-.869,5);
    add(5,9.632,-5.650,4); add(5,10.544,-.554,6); add(5,10.225,-.221,6);
    const std::vector<size_t> expected{5,10,13,14,17,20};
    check(Finder::seedPaths(points,cfg,false).empty(), "Run 93 baseline");
    auto paths = Finder::seedPaths(points,cfg,true);
    check(std::count(paths.begin(),paths.end(),expected)==1, "missing alternative seed");
    for (const auto& path:paths) check(path.size()==6,"only add six-layer seeds");
    std::reverse(points.begin(),points.end());
    check(Finder::seedPaths(points,cfg,true)==paths, "recovery permutation");
    for (size_t l=0;l<6;++l) points.push_back(hit(100+l,l,40.));
    const auto base=Finder::seedPaths(points,cfg,false);
    const auto extended=Finder::seedPaths(points,cfg,true);
    check(!base.empty() && extended.size()>base.size() &&
          std::equal(base.begin(),base.end(),extended.begin()), "preserve original seed order");
    pass("TF 10339 additive second-choice recovery");

    // A separate three-layer path is exactly 5 mm from the prediction in
    // both directions (3 mm in Y and 4 mm in Z). It must be appended after
    // the preferred pass, including its recovered six-layer alternatives.
    points.push_back(hit(200,0,-40.));
    points.push_back(hit(201,1,-38.5,2.));
    points.push_back(hit(202,2,-40.));
    const std::vector<size_t> edge{200,201,202};
    for (double radius : {1.,3.}) {
      auto combined=cfg;
      combined.preferredSeedResidual=radius;
      combined.maxResidual=5.;
      for (bool recover : {false,true}) {
        auto want=recover ? extended : base;
        want.push_back(edge);
        check(Finder::seedPaths(points,combined,recover)==want,
              "preferred seed order, deduplication and inclusive 5 mm edge");
      }
    }
    check(Finder::seedPaths(points,cfg,true)==extended,"legacy 1 mm seed search unchanged");
    auto wide=cfg;
    wide.maxResidual=5.;
    points.back().z=-.001;
    check(Finder::seedPaths(points,wide,true)==extended,"outside radial 5 mm seed cut");
    for (double invalid : {-1.,5.,6.}) {
      wide.preferredSeedResidual=invalid;
      bool threw=false;
      try { Finder::seedPaths(points,wide,true); }
      catch (const std::invalid_argument&) { threw=true; }
      check(threw,"reject invalid preferred seed radius");
    }
    pass("Run 93 preferred and wide seed passes");
  }
  {
    using namespace eicrecon::telescope;
    const double v = .997;
    const double length = mosaixDownstreamPath(249.,450.,v);
    check(std::abs(249.+length*v-451.)<1.e-9,"reverse start plane");
    bool invalid = false;
    try { mosaixDownstreamPath(249.,450.,-v); }
    catch (const std::runtime_error&) { invalid=true; }
    check(invalid,"reverse propagation must keep momentum +X");
    MosaixPassMatches matches;
    check(!matches.duplicate({3,2,1,0},{5,4},false), "first forward");
    check(!matches.duplicate({3,2,1,0},{5,4},false), "retain baseline forward alternatives");
    check(matches.duplicate({0,1,2,3},{4,5},true), "reverse exact duplicate");
    check(matches.duplicate({2,3,4,5},{0,1},true), "complementary 4+2 duplicate");
    check(!matches.duplicate({1,2,3,4,5},{0},true), "allow stronger reverse candidate");
    check(!matches.duplicate({1,6,7,9},{},true), "allow distinct reverse candidate");
    pass("reverse endpoint and direction-independent duplicate handling");
  }
  std::cout<<"MOSAIX_TRACK_CANDIDATE_TEST_OK "<<passed<<'\n';
}
