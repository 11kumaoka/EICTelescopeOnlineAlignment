#include "TrackCandidateFinder.h"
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
  std::cout<<"MOSAIX_TRACK_CANDIDATE_TEST_OK "<<passed<<'\n';
}
