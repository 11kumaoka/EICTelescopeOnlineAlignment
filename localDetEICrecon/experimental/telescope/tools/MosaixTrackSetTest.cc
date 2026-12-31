#include "../alignment/MosaixTrackSet.h"

using namespace eicrecon::telescope;
using Json = nlohmann::json;

void check(bool ok) {
  if (!ok) throw std::runtime_error("MOSAIX set boundary test failed");
}

template <class F>
void reject(F f) {
  try { f(); } catch (const std::runtime_error&) { return; }
  throw std::runtime_error("Accepted invalid MOSAIX track set metadata");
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
  // Both the initial TF and an incomplete final interval retain their original ID.
  spec["firstTF"] = 0u;
  spec["alignmentStatus"] = "INCOMPLETE";
  child["tfID"] = child["inputSequence"] = 0u;
  MosaixSetProvenance(spec).annotate(child, "run-93-test");
  check(child["originalTFID"] == 0u && child["alignmentStatus"] == "INCOMPLETE");
  spec["count"] = 0u;
  reject([&] { (void)MosaixSetProvenance(spec); });
}
