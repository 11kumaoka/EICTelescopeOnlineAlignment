#pragma once

#include <cstdint>
#include <stdexcept>
#include <string>
#include <nlohmann/json.hpp>

namespace eicrecon::telescope {

// A replay has its own local TF numbering and a single DD4hep snapshot.
// Keep local keys intact for reconstruction and add the original acquisition key.
class MosaixSetProvenance {
  using Json = nlohmann::json;
  Json fields;
  std::uint64_t first = 0, count = 0;
  Json run;
public:
  explicit MosaixSetProvenance(const Json& spec) {
    for (const auto* key : {"firstTF", "count", "trackSetID", "alignmentIteration", "runNumber"})
      if (!spec.at(key).is_number_unsigned())
        throw std::runtime_error("Invalid MOSAIX track set identifier or interval");
    first = spec.at("firstTF").get<std::uint64_t>();
    count = spec.at("count").get<std::uint64_t>();
    run = spec.at("runNumber");
    for (const auto* key : {"sourceRunID", "trackSetID", "initialCalibrationID", "appliedCalibrationID",
                            "geometryHash", "alignmentIteration", "alignmentStatus"})
      fields[key] = spec.at(key);
    if (!count || count - 1 > UINT64_MAX - first ||
        fields.at("sourceRunID").get<std::string>().empty() ||
        fields.at("initialCalibrationID").get<std::string>().empty() ||
        fields.at("appliedCalibrationID").get<std::string>().empty() ||
        fields.at("geometryHash").get<std::string>().size() != 64 ||
        (fields.at("alignmentStatus") != "STABLE" && fields.at("alignmentStatus") != "INCOMPLETE" &&
         fields.at("alignmentStatus") != "NOT_CONVERGED" && fields.at("alignmentStatus") != "GEOMETRY_CONVERGED"))
      throw std::runtime_error("Invalid MOSAIX track set calibration");
  }

  void annotate(Json& event, const std::string& runId) const {
    const auto tf = event.at("tfID").get<std::uint64_t>();
    if (tf >= count || event.at("inputSequence") != tf || event.at("alignmentVersion") != 0 ||
        event.at("run") != run || fields.at("sourceRunID") != runId)
      throw std::runtime_error("MOSAIX parent outside its frozen track set");
    event.update(fields);
    event["originalTFID"] = first + tf;
  }
};

} // namespace eicrecon::telescope
