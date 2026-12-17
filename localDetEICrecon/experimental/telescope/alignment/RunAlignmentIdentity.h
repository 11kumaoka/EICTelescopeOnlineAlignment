#pragma once

#include <JANA/JApplication.h>
#include <nlohmann/json.hpp>
#include <openssl/evp.h>

#include <array>
#include <fstream>
#include <memory>
#include <stdexcept>

namespace telescope {

inline std::string alignmentFileDigest(const std::string& path) {
  std::ifstream input(path, std::ios::binary);
  std::unique_ptr<EVP_MD_CTX, decltype(&EVP_MD_CTX_free)> context(
      EVP_MD_CTX_new(), EVP_MD_CTX_free);
  if (!input || !context || EVP_DigestInit_ex(context.get(), EVP_sha256(), nullptr) != 1) {
    throw std::runtime_error("Cannot hash alignment input: " + path);
  }
  std::array<char, 8192> block;
  while (input) {
    input.read(block.data(), block.size());
    if (EVP_DigestUpdate(context.get(), block.data(), input.gcount()) != 1) {
      throw std::runtime_error("Cannot hash alignment input: " + path);
    }
  }
  std::array<unsigned char, 32> bytes;
  unsigned int size = 0;
  if (input.bad() || EVP_DigestFinal_ex(context.get(), bytes.data(), &size) != 1 ||
      size != bytes.size()) {
    throw std::runtime_error("Cannot read alignment input: " + path);
  }
  std::string digest;
  constexpr char hex[] = "0123456789abcdef";
  for (const auto byte : bytes) {
    digest += hex[byte >> 4];
    digest += hex[byte & 15];
  }
  return digest;
}

inline nlohmann::json runAlignmentIdentity(JApplication& app,
                                           const std::string& configParameter = "TelescopeMille:config") {
  auto& parameters = *app.GetJParameterManager();
  const auto xml = parameters.GetParameterValue<std::vector<std::string>>("dd4hep:xml_files");
  if (xml.size() != 1) {
    throw std::runtime_error("Live alignment requires exactly one starting compact XML");
  }
  return {{"base_geometry_sha256", alignmentFileDigest(xml.front())},
          {"alignment_config_sha256", alignmentFileDigest(
              parameters.GetParameterValue<std::string>(configParameter))}};
}

} // namespace telescope
