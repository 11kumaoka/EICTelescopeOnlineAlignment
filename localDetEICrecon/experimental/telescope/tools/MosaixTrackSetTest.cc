#include "../alignment/MosaixTrackSet.h"
#include <sstream>

using namespace eicrecon::telescope;
using Json = nlohmann::json;

void check(bool ok) {
  if (!ok) throw std::runtime_error("MOSAIX set boundary test failed");
}

template <class F>
void reject(F f) {
  try { f(); } catch (const std::runtime_error&) { return; }
  throw std::runtime_error("Accepted invalid MOSAIX acquisition time");
}

int main() {
  Json spec = {{"sourceRunID","run-93-test"}, {"runNumber",93u}, {"trackSetID",7u},
               {"firstTF",9114u}, {"count",28u}, {"alignmentIteration",3u},
               {"initialCalibrationID","v0"}, {"appliedCalibrationID","set-7"},
               {"geometryHash",std::string(64, 'f')}, {"alignmentStatus","STABLE"}};
  const MosaixSetProvenance provenance(spec);
  Json child = {{"run",93u}, {"tfID",27u}, {"inputSequence",27u}, {"alignmentVersion",0u}};
  provenance.annotate(child, "run-93-test");
  check(child["originalTFID"] == 9141u && child["tfID"] == 27u && child["trackSetID"] == 7u &&
        child["appliedCalibrationID"] == "set-7" && child["alignmentStatus"] == "STABLE");
  auto pending = spec;
  pending["alignmentStatus"] = "GEOMETRY_CONVERGED";
  MosaixSetProvenance(pending).annotate(child, "run-93-test");
  check(child["alignmentStatus"] == "GEOMETRY_CONVERGED");
  pending["alignmentStatus"] = "ITERATING";
  reject([&] { (void)MosaixSetProvenance(pending); });
  reject([&] { provenance.annotate(child, "run-93-other"); });
  child["tfID"] = child["inputSequence"] = 28u;
  reject([&] { provenance.annotate(child, "run-93-test"); });
  spec["firstTF"] = UINT64_MAX;
  reject([&] { (void)MosaixSetProvenance(spec); });
  auto event = Json::parse(R"({"tfID":0,"timeBasis":"tf_relative_window",
    "hits":[{"nominalWindow":{"durationSeconds":[50000000,1000000000000]}}]})");
  std::stringstream log;
  for (const auto& [id, offset] : std::map<unsigned, unsigned>{{0,0},{1,12},{2,48},{3,60},{4,12}})
    log << Json{{"run_id","abc"},{"run_number",93},{"timeframe_id",id},{"offset",offset}} << '\n';
  MosaixSetClock clock;
  MosaixSetSpan span;
  auto read = [&](unsigned tf) {
    event["tfID"] = tf;
    return clock.read(log, event, "abc", 93);
  };
  check(!span.expired(read(0), 48));
  span.accept(read(0));
  check(!span.expired(read(0), 48));
  check(!span.expired(read(1), 48));
  span.accept(read(1));
  check(span.expired(read(2), 48) && span.first == 0 && span.last == 12);
  span = {};
  check(!span.expired(read(2), 48));
  span.accept(read(2));
  check(span.first == 48 && span.last == 48);
  check(read(3) == 60);
  reject([&] { read(2); });
  reject([&] { read(4); });

  MosaixSetClock skipped;
  std::istringstream again(log.str());
  event["tfID"] = 2u;
  check(skipped.read(again, event, "abc", 93) == 48);
  event["tfID"] = 3u;
  reject([&] { skipped.read(again, event, "wrong", 93); });
  MosaixSetClock empty;
  std::istringstream truncated(R"({"run_id":"abc","run_number":93,"timeframe_id":0,"offset":0})");
  event["tfID"] = 0u;
  reject([&] { empty.read(truncated, event, "abc", 93); });
  event["hits"][0]["nominalWindow"]["durationSeconds"][0] = 25000000u;
  std::istringstream fresh(log.str());
  reject([&] { empty.read(fresh, event, "abc", 93); });
}
