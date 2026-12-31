#pragma once

#include "../MosaixLayout.h"

#include <algorithm>
#include <array>
#include <fstream>
#include <nlohmann/json.hpp>
#include <vector>

namespace telescope {
struct MosaixParameter {
  int column; // NativeEquation global columns, mm then rad
  const char* axis;
  const char* name;
  int label(int layer) const { return 800001 + 100 * layer + column; }
};
inline constexpr std::array<MosaixParameter,6> mosaixParameters{{
    {0,"X","global_x"}, {1,"Y","global_y"}, {2,"Z","global_z"}, {3,"Rx","global_rx"},
    {4,"Ry","global_ry"}, {5,"Rz","global_rz"}}};

inline std::vector<MosaixParameter> mosaixModel(const std::string& mode) {
  const auto& p = mosaixParameters;
  if (mode == "yz") return {p[1],p[2]};
  if (mode == "yzrx") return {p[1],p[2],p[3]};
  // Keep old diagnostic receipts decodable. Only xyzrxyz includes the beam axis.
  if (mode == "full") return {p.begin()+1,p.end()};
  if (mode == "xyzrxyz") return {p.begin(),p.end()};
  for (int i=3; i<6; ++i)
    if (mode == p[i].axis) return {p[i]};
  throw std::invalid_argument("Unknown MOSAIX alignment mode");
}

inline nlohmann::json mosaixLegacy() {
  return {{"schema","mosaix-layer-yz-v1"}, {"unit","mm"},
          {"fixed_layers",{0,5}}, {"labels",{{800102,800103},{800202,800203},{800302,800303},{800402,800403}}}};
}

inline std::vector<int> mosaixLayers(const nlohmann::json& values) {
  std::vector<int> result;
  if (!values.is_array() || values.empty()) throw std::invalid_argument("Missing MOSAIX layers");
  for (const auto& v : values) {
    if (!v.is_number_integer() || v < 0 || v >= mosaix_layers::maxCount) throw std::invalid_argument("Invalid MOSAIX layer");
    result.push_back(v.get<int>());
  }
  std::sort(result.begin(),result.end());
  if (std::adjacent_find(result.begin(),result.end()) != result.end())
    throw std::invalid_argument("Duplicate MOSAIX layer");
  return result;
}

inline std::vector<int> mosaixActiveLayers(const nlohmann::json& config) {
  auto active = mosaixLayers(config.value("active_layers", nlohmann::json::array({0,1,2,3,4,5})));
  if (active.size() < 4) throw std::invalid_argument("MOSAIX alignment requires at least four active layers");
  return active;
}

inline std::vector<int> mosaixFixedLayers(const nlohmann::json& config) {
  const auto fixed = config.value("fixed_layers", nlohmann::json::array({0,5}));
  if (fixed.is_array() && fixed.empty()) {
    const auto mode = config.value("mode", "");
    if (mode == "yz" || mode == "yzrx" || mode == "xyzrxyz") return {};
    throw std::invalid_argument("All-layer alignment requires an explicit supported mode");
  }
  return mosaixLayers(fixed);
}

inline std::vector<int> mosaixTargets(const nlohmann::json& config) {
  const auto fixed = mosaixFixedLayers(config);
  const auto active = mosaixActiveLayers(config);
  if (fixed.empty()) {
    if (config.contains("target_layers") && mosaixLayers(config.at("target_layers")) != active)
      throw std::invalid_argument("All-layer alignment requires all active targets");
    return active;
  }
  if (fixed.size()!=2 || !std::includes(active.begin(),active.end(),fixed.begin(),fixed.end()))
    throw std::invalid_argument("Expected two active MOSAIX reference layers");
  std::vector<int> available;
  for (int i : active)
    if (i!=fixed[0] && i!=fixed[1]) available.push_back(i);
  if (!config.contains("target_layers")) return available;
  auto targets = mosaixLayers(config.at("target_layers"));
  if (!std::includes(available.begin(),available.end(),targets.begin(),targets.end()))
    throw std::invalid_argument("Cannot move a reference layer");
  return targets;
}

inline std::size_t mosaixFitRank(const nlohmann::json& config) {
  const auto model = mosaixModel(config.value("mode","yz"));
  auto n = mosaixTargets(config).size() * model.size();
  // The worker removes a constant and linear trend from each translation,
  // and a common rotation from each rotation axis, with no fixed plane.
  if (mosaixFixedLayers(config).empty())
    for (const auto& p : model) n -= (p.column < 3 ? 2 : 1);
  return n;
}

inline nlohmann::json mosaixSettings(const std::string& path) {
  using Json = nlohmann::json;
  if (path.empty()) return Json::object();
  const auto config = Json::parse(std::ifstream(path));
  if (config == mosaixLegacy()) return Json::object();
  const auto mode = config.at("mode").get<std::string>();
  mosaixModel(mode);
  if (config.at("schema")!="mosaix-layer-rigid-v1" || !config.contains("fixed_layers") ||
      config.size()!=3u+config.contains("target_layers")+config.contains("active_layers")+
                     config.contains("min_layers")+config.contains("require_endpoints")+config.contains("max_outliers"))
    throw std::invalid_argument("Invalid MOSAIX alignment configuration");
  auto targets = mosaixTargets(config);
  auto fixed = mosaixFixedLayers(config);
  const auto active = mosaixActiveLayers(config);
  Json fields = Json::object();
  if (config.contains("min_layers")) {
    const auto& minimum = config.at("min_layers");
    if (!minimum.is_number_integer() || minimum < 4 || minimum >= active.size())
      throw std::invalid_argument("min_layers must be at least four and below the tracking layer count");
    fields["min_layers"] = minimum;
  }
  if (config.contains("require_endpoints")) {
    if (!config.at("require_endpoints").is_boolean())
      throw std::invalid_argument("require_endpoints must be boolean");
    if (config.at("require_endpoints").get<bool>()) {
      if (!fields.contains("min_layers") ||
          (!fixed.empty() && fixed != std::vector<int>{active.front(),active.back()}))
        throw std::invalid_argument("require_endpoints needs a minimum and both endpoints as references or no fixed layer");
      fields["require_endpoints"] = true;
    }
  }
  if (config.contains("max_outliers")) {
    const auto& limit = config.at("max_outliers");
    if (!limit.is_number_integer() || (limit != 0 && limit != 1) ||
        (limit == 1 && !fields.contains("require_endpoints")))
      throw std::invalid_argument("max_outliers=1 requires both endpoints and room for a missing layer");
    if (limit == 1) fields["max_outliers"] = 1;
  }
  if (mode!="yz" || fixed.empty()) fields["mode"]=mode;
  // Keep the historical identity byte-for-byte for existing runs.
  if (config.contains("active_layers")) fields["active_layers"] = active;
  if (fixed!=std::vector<int>{0,5} || config.contains("target_layers") || config.contains("active_layers")) {
    fields["fixed_layers"]=fixed;
    fields["target_layers"]=targets;
  }
  return fields;
}
} // namespace telescope
