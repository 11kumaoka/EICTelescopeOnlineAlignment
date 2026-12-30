#include "../splitting/MosaixAttemptLog.h"
#include <chrono>
#include <filesystem>
#include <iostream>

int main() {
  using Log = eicrecon::telescope::MosaixAttemptLog;
  namespace fs = std::filesystem;
  const auto path = fs::temp_directory_path() /
      ("mosaix-audit-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
  const auto output = path.string() + ".attempts.zlib";
  try {
    Log log;
    log.open(path.string());
    const std::string a = R"({"eventID":1,"tfID":2,"attempts":[]})";
    const std::string b(5000, 'b');
    const auto first = Log::compress(a), second = Log::compress(b);
    auto check = [&](std::uint64_t offset, const Log::Frame& frame, const std::string& expected) {
      std::ifstream in(output, std::ios::binary);
      in.seekg(offset);
      std::vector<Bytef> bytes(frame.bytes.size());
      in.read(reinterpret_cast<char*>(bytes.data()), bytes.size());
      std::string raw(frame.rawSize, ' ');
      uLongf n = raw.size();
      if (!in || uncompress(reinterpret_cast<Bytef*>(raw.data()), &n, bytes.data(), bytes.size()) != Z_OK ||
          n != raw.size() || raw != expected)
        throw std::runtime_error("Invalid or unpublished CKF frame");
    };
    if (log.append(first) != 0 || log.append(second) != first.bytes.size()) return 1;
    check(first.bytes.size(), second, b);
    check(0, first, a);
    log.close();
    log.open(path.string());
    const auto next = first.bytes.size() + second.bytes.size();
    if (log.append(first) != next) throw std::runtime_error("Incorrect append offset");
    log.close();
    check(next, first, a);
    fs::remove(output);
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    fs::remove(output);
    return 1;
  }
}
