#include "../streaming/MosaixReplayJournal.h"
#include "MosaixQueueCommit.h"

#include <chrono>
#include <fstream>
#include <iostream>
#include <iterator>
#include <stdexcept>
#include <string>

namespace fs = std::filesystem;
using namespace eic::telescope::streaming;

namespace {
void check(bool condition, const char* what) {
  if (!condition) throw std::runtime_error(what);
}

std::string read(const fs::path& path) {
  std::ifstream input(path, std::ios::binary);
  check(input.is_open(), "Missing replay file");
  return {std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>()};
}

std::uint64_t offset(const fs::path& file, unsigned position) {
  auto bytes = read(file);
  std::uint64_t result = 0;
  for (unsigned i = 0; i < 8; ++i)
    result |= std::uint64_t(static_cast<unsigned char>(bytes.at(position*8+i))) << (8*i);
  return result;
}

void verify(const fs::path& root) {
  const MosaixTimeframe empty{0, {}};
  const MosaixTimeframe hits{1, {{6, 11, 155, 443, 4294967295u},
                                {0, 1, 2, 3, 4}, {0, 1, 2, 3, 4}}, 127};
  const MosaixTimeframe sparse{2, {}, 29};
  const std::string first = "{\"timeframe_id\":0,\"hits\":[]}\n";
  const std::string second = "{\"timeframe_id\":1,\"hits\":[[6,11,155,443,4294967295],"
                             "[0,1,2,3,4],[0,1,2,3,4]],\"active_layer_mask\":127}\n";
  const std::string third = "{\"timeframe_id\":2,\"hits\":[],\"active_layer_mask\":29}\n";
  const auto wire = root/"received/wire";
  const auto index = wire/"sealed.u64";
  MosaixReplayJournal replay(root/"received", 2);
  check(read(wire/"manifest.json") == "{\"segment_tfs\":2}\n", "Missing segment limit");
  bool ack = false;
  auto record = [](const char*) {};
  transport::commitMosaixData([&] { replay.append(empty); return true; }, [&] {
    check(read(wire/"000000000000.jsonl") == first, "Ack before journal publication");
    ack = true;
  }, record);
  check(ack && read(index).empty(), "Early release of live data");
  replay.append(hits);
  check(read(wire/"000000000000.jsonl") == first+second, "Changed mask, order or duplicate hits");
  check(offset(index, 0) == first.size()+second.size(), "Bad first byte boundary");
  fs::remove(wire/"000000000000.jsonl"); // coordinator reclaims a verified prefix
  replay.append(sparse);
  check(read(wire/"000000000001.jsonl") == third, "Missing rotated tail");
  check(read(index).size() == 8, "Prematurely sealed partial tail");
  replay.finish();
  check(offset(index, 1) == first.size()+second.size()+third.size(), "Bad tail byte boundary");
  MosaixReplayJournal retained(root/"retained", 0);
  retained.append(empty);
  retained.append(hits);
  retained.append(sparse);
  retained.finish();
  check(read(root/"retained/wire.jsonl") == first+second+third, "Legacy data differs");
  try {
    MosaixReplayJournal collision(root/"retained", 0);
    throw std::logic_error("Reused a previous Run");
  } catch (const std::runtime_error&) {}
  {
    MosaixReplayJournal interrupted(root/"interrupted", 2);
    interrupted.append(empty);
    try {
      interrupted.append(empty);
      throw std::logic_error("Accepted duplicate TF");
    } catch (const std::runtime_error&) {}
  }
  check(read(root/"interrupted/wire/sealed.u64").empty(), "Sealed failed run tail");
  MosaixReplayJournal blocked(root/"blocked", 1);
  std::ofstream(root/"blocked/wire/000000000000.jsonl") << "preserve";
  ack = false;
  try {
    transport::commitMosaixData([&] { blocked.append(empty); return true; },
                                 [&] { ack = true; }, record);
    throw std::logic_error("Opened existing replay file");
  } catch (const std::system_error&) {}
  check(!ack && read(root/"blocked/wire/000000000000.jsonl") == "preserve",
        "Ack or overwrite on replay failure");
}
} // namespace

int main() {
  auto root = fs::temp_directory_path() / ("mosaix-replay-" +
    std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
  if (!fs::create_directory(root)) return 1;
  try {
    verify(root);
  } catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    fs::remove_all(root);
    return 1;
  }
  fs::remove_all(root);
}
