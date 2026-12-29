#pragma once

#include <cstdint>
#include <istream>
#include <optional>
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

// In ordered replay the builder flushes a TF's origin before sending it.
// Use the same parent timestamp for every child, even across skipped STFs.
class MosaixSetClock {
  std::uint64_t next = 0, offset = 0;
public:
  std::uint64_t read(std::istream& input, const nlohmann::json& event,
                     const std::string& runId, std::uint64_t run) {
    const auto& duration = event.at("hits").at(0).at("nominalWindow").at("durationSeconds");
    if (event.at("timeBasis") != "tf_relative_window" || !event.at("tfID").is_number_unsigned() ||
        !duration.is_array() || duration.size() != 2 || !duration.at(0).is_number_unsigned() ||
        !duration.at(1).is_number_unsigned())
      throw std::runtime_error("Missing MOSAIX acquisition time");
    const auto denominator = duration.at(1).get<std::uint64_t>();
    if (!denominator || denominator % 20000 || duration.at(0) != denominator / 20000)
      throw std::runtime_error("Timed MOSAIX track sets require 50 us windows");
    const auto tf = event.at("tfID").get<std::uint64_t>();
    if (tf == UINT64_MAX || (next && tf < next - 1))
      throw std::runtime_error("Unordered MOSAIX track set input");
    while (next <= tf) {
      std::string line;
      if (!std::getline(input, line) || input.eof())
        throw std::runtime_error("Missing MOSAIX TF origin");
      const auto row = nlohmann::json::parse(line);
      if (row.at("run_id") != runId || row.at("run_number") != run ||
          !row.at("timeframe_id").is_number_unsigned() || row.at("timeframe_id") != next ||
          !row.at("offset").is_number_unsigned() || row.at("offset") < offset)
        throw std::runtime_error("Inconsistent MOSAIX TF origin");
      offset = row.at("offset").get<std::uint64_t>();
      ++next;
    }
    return offset;
  }
};

struct MosaixSetSpan {
  std::optional<std::uint64_t> first;
  std::uint64_t last = 0;

  bool expired(std::uint64_t window, std::uint64_t limit) const {
    return first && window - *first >= limit;
  }

  void accept(std::uint64_t window) {
    if (!first) first = window;
    last = window;
  }
};
} // namespace eicrecon::telescope
