#pragma once

#include "AlignedDD4hepDetectorElement.h"
#include "RunAlignmentIdentity.h"
#include <openssl/sha.h>
#include <map>

namespace telescope {
inline std::string mosaixDigest(const nlohmann::json& value) {
  const auto text = value.dump();
  unsigned char hash[SHA256_DIGEST_LENGTH];
  SHA256(reinterpret_cast<const unsigned char*>(text.data()), text.size(), hash);
  std::string hex;
  for (auto byte : hash) {
    hex += "0123456789abcdef"[byte >> 4];
    hex += "0123456789abcdef"[byte & 15];
  }
  return hex;
}

inline nlohmann::json mosaixIdentity(JApplication& app, bool requireConfig) {
  const auto config = app.GetJParameterManager()->GetParameterValue<std::string>("MosaixSplitting:alignmentConfig");
  const nlohmann::json expected = {{"schema","mosaix-layer-yz-v1"}, {"unit","mm"},
      {"fixed_layers",{0,5}}, {"labels",{{800102,800103},{800202,800203},{800302,800303},{800402,800403}}}};
  if (config.empty() && !requireConfig) {
    const auto xml = app.GetJParameterManager()->GetParameterValue<std::vector<std::string>>("dd4hep:xml_files");
    if (xml.size() != 1) throw std::runtime_error("Expected one MOSAIX compact");
    return {{"base_geometry_sha256",alignmentFileDigest(xml.front())},
            {"alignment_config_sha256",mosaixDigest(expected)}};
  }
  if (config.empty() || nlohmann::json::parse(std::ifstream(config)) != expected)
    throw std::runtime_error("Expected MOSAIX layer Y/Z configuration");
  return runAlignmentIdentity(app, "MosaixSplitting:alignmentConfig");
}

// Bind the base compact and ordered absolute ACTS transforms, including inherited shifts.
inline std::string mosaixSnapshot(const nlohmann::json& identity, uint64_t version,
                                  const SensorTransforms& transforms) {
  std::map<uint64_t, std::vector<double>> ordered;
  for (const auto& [volume, transform] : transforms)
    ordered[volume].assign(transform.matrix().data(), transform.matrix().data()+16);
  return mosaixDigest(nlohmann::json::array({identity, version, ordered}));
}
} // namespace telescope
