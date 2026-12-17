#pragma once

#include "MosaixIdentity.h"
#include "MosaixCellID.h"
#include <filesystem>


namespace telescope {
// Only read artifacts from the run's own output directories. Never follow
// filenames supplied by the candidate. The operator controls mailbox writes.
inline nlohmann::json verifyMosaixApproval(const nlohmann::json& candidate,
                                          const nlohmann::json& active,
                                          const std::filesystem::path& mailbox,
                                          const std::filesystem::path& batches,
                                          bool allowWarnings) {
  using Json = nlohmann::json;
  auto require = [](bool ok, const char* reason) {
    if (!ok) throw std::invalid_argument(reason);
  };
  require(candidate.at("schema") == "mosaix-simulation-approval-v1" &&
          candidate.at("status") == "approved" && candidate.at("manual_approval") == true &&
          candidate.at("holdout_validated") == false && candidate.at("applied") == false,
          "Explicit simulation approval required");
  for (auto key : {"run_id","run_number","identity","snapshot_sha256"})
    require(candidate.at(key) == active.at(key), "Wrong run, compact, config or snapshot");
  require(candidate.at("parent_version") == active.at("version") &&
          candidate.at("batch_sequence").is_number_unsigned(), "Stale or invalid batch");
  auto stem = "v"+active.at("version").dump()+"-batch-"+candidate.at("batch_sequence").dump();
  const auto job = mailbox/"jobs"/stem;
  const auto receiptPath = batches/(stem+".complete.json");
  const auto resultPath = job/"result.json";
  auto receipt = Json::parse(std::ifstream(receiptPath));
  auto result = Json::parse(std::ifstream(resultPath));
  require(receipt.at("pede_eligible") == true && receipt.at("version") == active.at("version") &&
          receipt.at("accepted_tracks") == receipt.at("batch_size") &&
          receipt.at("accepted_tracks") == result.at("accepted_tracks") &&
          result.at("receipt_sha256") == alignmentFileDigest(receiptPath.string()) &&
          candidate.at("result_sha256") == alignmentFileDigest(resultPath.string()) &&
          candidate.at("res_sha256") == alignmentFileDigest((job/"millepede.res").string()) &&
          receipt.at("binary_sha256") == alignmentFileDigest((batches/(stem+".mille.dat")).string()),
          "MOSAIX fit artifact mismatch");
  for (auto key : {"run_id","run_number","identity","snapshot_sha256","parent_version",
                   "batch_sequence","fit_id","binary_sha256"})
    require(receipt.at(key) == candidate.at(key) && result.at(key) == candidate.at(key),
            "MOSAIX lineage mismatch");
  for (auto key : {"res_sha256","receipt_sha256","pede_status","estimates"})
    require(candidate.at(key) == result.at(key), "Changed Pede result");
  const auto status = result.at("pede_status");
  require(result.at("applied") == false && result.at("rank") == 8 && result.at("exit_code") == 0 &&
          ((status == "0" && result.at("status") == "fitted") ||
           (status == "1" && result.at("status") == "fitted_with_warnings" &&
            allowWarnings && candidate.at("allow_simulation_warning") == true)),
          "Failed Pede or unapproved warning");

  Json next = candidate;
  Json increments = Json::object();
  Json cumulative = active.at("cumulative_mm");
  const auto& estimates = result.at("estimates");
  require(estimates.is_array() && estimates.size() == 8, "Expected eight parameters");
  Json corrections = Json::array();
  for (int layer = 1; layer <= 4; ++layer) {
    auto key = std::to_string(layer);
    std::array<double,3> delta{};
    for (int axis = 1; axis <= 2; ++axis) {
      const auto& e = estimates.at(2*(layer-1)+axis-1);
      int label = 800001+100*layer+axis;
      double value = e.at("value"), error = e.at("error");
      require(e.at("label") == label && e.at("layer") == layer && e.at("unit") == "mm" &&
              e.at("axis") == (axis == 1 ? "Y" : "Z") && std::isfinite(value) &&
              std::isfinite(error) && error > 0 && result.at("parameters").at(std::to_string(label)) == value,
              "Invalid MOSAIX label or value");
      delta[axis] = value;
      cumulative.at(key).at(axis) = cumulative.at(key).at(axis).get<double>() + value;
    }
    increments[key] = delta;
    for (int tile=0; tile<12; ++tile)
      corrections.push_back({{"volume_id",eic::telescope::streaming::mosaixCellID(layer,tile,0,0)},
                             {"translation_mm",delta},{"rotation_vector_rad",{0.,0.,0.}}});
  }
  require(candidate.at("corrections") == corrections, "Invalid MOSAIX tile mapping or displacement");
  // Check the exact review artifact as well as the independently decoded fit.
  const auto reviewed = job/"candidate.json";
  require(candidate.at("candidate_sha256") == alignmentFileDigest(reviewed.string()) &&
          candidate.at("approved_unix_ns").is_number_unsigned() &&
          candidate.at("allow_simulation_warning").is_boolean(), "Missing review evidence");
  auto original = candidate;
  original.erase("candidate_sha256");
  original.erase("approved_unix_ns");
  original.update({{"status","awaiting_approval"},{"manual_approval",false},
                   {"allow_simulation_warning",false}});
  require(original == Json::parse(std::ifstream(reviewed)), "Approval differs from reviewed candidate");
  next["increment_mm"] = increments;
  next["cumulative_mm"] = cumulative;
  next["parent_snapshot_sha256"] = active.at("snapshot_sha256");
  return next;
}
} // namespace telescope
