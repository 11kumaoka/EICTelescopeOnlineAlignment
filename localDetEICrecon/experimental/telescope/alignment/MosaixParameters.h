#pragma once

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
inline constexpr std::array<MosaixParameter,5> mosaixParameters{{
    {1,"Y","global_y"}, {2,"Z","global_z"}, {3,"Rx","global_rx"},
    {4,"Ry","global_ry"}, {5,"Rz","global_rz"}}};

inline std::vector<MosaixParameter> mosaixModel(const std::string& mode) {
  const auto& p = mosaixParameters;
  if (mode == "yz") return {p[0],p[1]};
  if (mode == "yzrx") return {p[0],p[1],p[2]};
  if (mode == "full") return {p.begin(),p.end()};
  for (int i=2; i<5; ++i)
    if (mode == p[i].axis) return {p[i]};
  throw std::invalid_argument("Unknown MOSAIX alignment mode");
}

inline nlohmann::json mosaixLegacy() {
  return {{"schema","mosaix-layer-yz-v1"}, {"unit","mm"},
          {"fixed_layers",{0,5}}, {"labels",{{800102,800103},{800202,800203},{800302,800303},{800402,800403}}}};
}

inline std::string mosaixMode(const std::string& path) {
  if (path.empty()) return "yz";
  const auto config = nlohmann::json::parse(std::ifstream(path));
  if (config == mosaixLegacy()) return "yz";
  const auto mode = config.at("mode").get<std::string>();
  mosaixModel(mode);
  if (config != nlohmann::json{{"schema","mosaix-layer-rigid-v1"},{"fixed_layers",{0,5}},{"mode",mode}})
    throw std::invalid_argument("Invalid MOSAIX alignment configuration");
  return mode;
}
} // namespace telescope
