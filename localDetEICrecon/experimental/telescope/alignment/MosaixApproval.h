#pragma once

#include "MosaixIdentity.h"
#include "MosaixCellID.h"
#include <filesystem>
#include <set>


namespace telescope {
// Only read artifacts from the run's own output directories. Never follow
// filenames supplied by the candidate. The operator controls mailbox writes.
inline nlohmann::json verifyMosaixApproval(const nlohmann::json& candidate,
                                          const nlohmann::json& active,
                                          const std::filesystem::path& mailbox,
                                          const std::filesystem::path& batches,
                                          bool allowWarnings, const std::string& policyHash,
                                          bool measured = false) {
  using Json = nlohmann::json;
  auto require = [](bool ok, const char* reason) {
    if (!ok) throw std::invalid_argument(reason);
  };
  const bool automatic = candidate.at("status") == "quality_approved";
  require(candidate.at("schema") == (measured ? "mosaix-measured-approval-v1" : "mosaix-simulation-approval-v1") &&
          (!measured || (automatic && !allowWarnings && candidate.at("allow_simulation_warning") == false)) &&
          candidate.at("applied") == false && candidate.at("manual_approval") == !automatic &&
          candidate.at("holdout_validated") == automatic &&
          candidate.value("automatic_approval", false) == automatic &&
          (automatic ? !policyHash.empty() : candidate.at("status") == "approved"),
          "Invalid or disabled MOSAIX approval mode");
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
  const auto mode = active.at("identity").value("mode","yz");
  const auto model = mosaixModel(mode);
  const auto targets = mosaixTargets(active.at("identity"));
  require(!automatic || mode == "yz" || mode == "yzrx" || (measured && mode == "xyzrxyz"), "Diagnostic rotation mode");
  const auto status = result.at("pede_status");
  require(result.at("applied") == false && result.at("rank") == mosaixFitRank(active.at("identity")) && result.at("exit_code") == 0 &&
          ((status == "0" && result.at("status") == "fitted") ||
           (status == "1" && result.at("status") == "fitted_with_warnings" &&
            allowWarnings && candidate.at("allow_simulation_warning") == true)),
          "Failed Pede or unapproved warning");

  Json next = candidate;
  Json increments = Json::object();
  Json cumulative = active.at("cumulative_mm");
  const auto& estimates = result.at("estimates");
  require(estimates.is_array() && estimates.size() == targets.size()*model.size(), "Wrong parameter count");
  Json rotations = Json::object();
  size_t index = 0;
  Json corrections = Json::array();
  for (int layer : targets) {
    auto key = std::to_string(layer);
    std::array<double,3> delta{};
    std::array<double,3> rotation{};
    for (const auto& p : model) {
      const auto& e = estimates.at(index++);
      int label = p.label(layer);
      double value = e.at("value"), error = e.at("error");
      require(e.at("label") == label && e.at("layer") == layer &&
              e.at("unit") == (p.column < 3 ? "mm" : "rad") &&
              e.at("axis") == p.axis && std::isfinite(value) &&
              std::isfinite(error) && error > 0 && result.at("parameters").at(std::to_string(label)) == value,
              "Invalid MOSAIX label or value");
      if (p.column >= 3) rotation[p.column-3] = value;
      else {
        delta[p.column] = value;
        cumulative.at(key).at(p.column) = cumulative.at(key).at(p.column).get<double>() + value;
      }
    }
    rotations[key] = rotation;
    increments[key] = delta;
    for (int tile=0; tile<12; ++tile)
      corrections.push_back({{"volume_id",eic::telescope::streaming::mosaixCellID(layer,tile,0,0)},
                             {"translation_mm",delta},{"rotation_vector_rad",rotation}});
  }
  require(candidate.at("corrections") == corrections, "Invalid MOSAIX tile mapping or displacement");
  require(candidate.at("approved_unix_ns").is_number_unsigned() &&
          candidate.at("allow_simulation_warning").is_boolean(), "Missing approval evidence");
  auto original = candidate;
  if (automatic) {
    const auto reportPath = job/"quality"/"decision.json";
    const auto evidence = Json::parse(std::ifstream(reportPath));
    original.erase("quality_sha256");
    require(candidate.at("quality_sha256") == alignmentFileDigest(reportPath.string()) &&
            evidence.at("policy_sha256") == policyHash && evidence.at("approved_candidate") == original &&
            evidence.at("status") == "quality_approved" && evidence.at("automatic_approval") == true,
            "Missing or changed quality decision");
    if (measured) {
      const auto policyPath = mailbox.parent_path()/"measured_policy.json";
      require(evidence.at("policy") == Json::parse(std::ifstream(policyPath)) &&
              alignmentFileDigest(policyPath.string()) == policyHash, "Measured quality policy changed");
      const auto& rules = evidence.at("policy").at("thresholds");
      const auto& decision = evidence.at("decision");
      const auto& held = evidence.at("holdout_batch");
      require(held.is_number_unsigned() && held > receipt.at("batch_sequence") &&
              decision.at("status") == "quality_approved" && decision.at("holdout_validated") == true &&
              decision.at("metrics").at("common_tfs").get<unsigned>() >= rules.at("min_common").get<unsigned>() &&
              decision.at("checks").is_object() && !decision.at("checks").empty(), "Missing measured validation");
      for (auto key : {"lineage", "disjoint", "pede_exit", "warning_free", "rank", "conditioning",
                       "increment", "uncertainty", "independent_solution", "artifacts",
                       "common_count", "holdout_observable"})
        require(decision.at("checks").at(key) == true, "Missing measured validation evidence");
      const auto& metrics = decision.at("metrics");
      require(metrics.at("gain").get<double>() - rules.at("min_significance").get<double>() *
              metrics.at("gain_se").get<double>() > rules.at("min_chi_gain").get<double>(),
              "Insufficient independent improvement");
      for (const auto& check : decision.at("checks"))
        require(check == true, "Failed measured quality check");
      const auto testStem = "v"+active.at("version").dump()+"-batch-"+held.dump();
      const auto testPath = batches/(testStem+".complete.json");
      const auto test = Json::parse(std::ifstream(testPath));
      require(test.at("pede_eligible") == true && test.at("batch_sequence") == held &&
              test.at("accepted_tracks") == test.at("batch_size") &&
              evidence.at("holdout_sha256") == alignmentFileDigest(testPath.string()) &&
              test.at("binary_sha256") == alignmentFileDigest((batches/(testStem+".mille.dat")).string()),
              "Changed validation batch");
      // A timed holdout may contain a different number of tracks. Both
      // sets must still satisfy the receiver's immutable acquisition policy.
      const auto& policy = evidence.at("policy");
      if (policy.contains("max_set_windows")) {
        const auto validTimedSet = [&](const Json& set) {
          for (auto key : {"track_limit","max_set_windows","first_window","last_window",
                           "accepted_tracks","batch_size"})
            if (!set.at(key).is_number_unsigned()) return false;
          const auto limit = set.at("track_limit").get<uint64_t>();
          const auto count = set.at("accepted_tracks").get<uint64_t>();
          const auto first = set.at("first_window").get<uint64_t>();
          const auto last = set.at("last_window").get<uint64_t>();
          return limit == policy.at("track_limit") && set.at("max_set_windows") == policy.at("max_set_windows") &&
                 count > 0 && count <= limit && set.at("events").is_array() && set.at("events").size() == count &&
                 first <= last && last - first < set.at("max_set_windows").get<uint64_t>() &&
                 set.at("close_reason") == (count == limit ? "count" : "time");
        };
        require(validTimedSet(receipt) && validTimedSet(test) &&
                receipt.at("last_window") < test.at("first_window"), "Invalid or overlapping acquisition sets");
      } else {
        require(test.at("accepted_tracks") == receipt.at("batch_size"), "Wrong validation batch size");
        for (auto key : {"track_limit","max_set_windows","first_window","last_window","close_reason"})
          require(!receipt.contains(key) && !test.contains(key), "Unexpected timed batch");
      }
      for (auto key : {"run_id","run_number","identity","snapshot_sha256","version","parent_version"})
        require(test.at(key) == receipt.at(key), "Wrong holdout geometry");
      if (mosaixFixedLayers(active.at("identity")).empty()) {
        const auto& gauge = result.at("gauge");
        require(gauge.at("layer_x_mm") == test.at("layer_x_mm") &&
                gauge.at("layer_x_mm") == receipt.at("layer_x_mm") &&
                gauge.at("free_parameters") == result.at("rank"), "Inconsistent all-layer gauge");
      }
      std::set<uint64_t> training;
      for (const auto& event : receipt.at("events")) training.insert(event.at("tf_id").get<uint64_t>());
      for (const auto& event : test.at("events"))
        require(!training.count(event.at("tf_id").get<uint64_t>()), "Overlapping training and holdout TF");
      for (const auto& e : estimates) {
        const auto axis = e.at("axis").get<std::string>();
        require(std::abs(e.at("value").get<double>()) <= rules.at("max_increment").at(axis).get<double>() &&
                e.at("error").get<double>() <= rules.at("max_error").at(axis).get<double>(),
                "Measured alignment exceeds displacement or uncertainty limit");
      }
    } else {
      const auto& checks = evidence.at("checks");
      for (auto key : {"pede_exit","labels","rank","finite","independent_solution","track_count",
                       "increment_limit","warning","active_snapshot","disjoint","common_count",
                       "bias_gain","chi2_gain","all_tracks","acceptance","outliers","reversal",
                       "policy","inputs_unchanged","snapshot_before_publication"})
        require(checks.at(key) == true, "Missing or failed quality check");
      const auto& policy = evidence.at("policy");
      require(receipt.at("accepted_tracks") >= policy.at("min_tracks").get<unsigned>() &&
              evidence.at("holdout").at("before").at("common").at("n") >= policy.at("min_common").get<unsigned>(),
              "Insufficient statistics");
      for (const auto& estimate : estimates)
        require(std::abs(estimate.at("value").get<double>()) <= policy.at(estimate.at("unit") == "rad" ? "max_increment_rad" : "max_increment_mm").get<double>(),
                "Excessive automatic increment");
      if (status == "1")
        require(result.at("warning") == "Ended with warnings (bad measurements)" &&
                policy.at("allowed_warning") == result.at("warning"), "Unexpected simulation warning");
    }
  } else {
    const auto reviewed = job/"candidate.json";
    require(candidate.at("candidate_sha256") == alignmentFileDigest(reviewed.string()), "Missing review evidence");
    original.erase("candidate_sha256");
    original.erase("approved_unix_ns");
    original.update({{"status","awaiting_approval"},{"manual_approval",false},
                     {"allow_simulation_warning",false}});
    require(original == Json::parse(std::ifstream(reviewed)), "Approval differs from reviewed candidate");
  }
  next["rotation_history_rad"] = active.value("rotation_history_rad", Json::array());
  next["rotation_history_rad"].push_back(rotations);
  next["increment_mm"] = increments;
  next["cumulative_mm"] = cumulative;
  next["parent_snapshot_sha256"] = active.at("snapshot_sha256");
  return next;
}
} // namespace telescope
