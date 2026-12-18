#pragma once

#include "MilleRecordOutput.h"
#include <filesystem>
#include <fcntl.h>
#include <unistd.h>
#include <nlohmann/json.hpp>
#ifdef TELESCOPE_MILLE_ZMQ
#include "MilleCollector.h"
#include "RunAlignmentIdentity.h"
#include "AlignmentContextFactory.h"
#endif

namespace eicrecon::telescope::versioned {
inline void reserve(const std::string& name) {
  const int fd=::open(name.c_str(),O_WRONLY|O_CREAT|O_EXCL,0644);
  if(fd<0)throw std::runtime_error("Mille prototype output must be new: "+name);::close(fd);
}
inline void save(const std::string& name,const nlohmann::json& report) {
  const int fd=::open(name.c_str(),O_WRONLY|O_CREAT|O_EXCL,0644);
  if(fd<0)throw std::runtime_error("Mille report output must be new");
  const auto data=report.dump(2)+"\n";std::size_t offset=0;
  while(offset<data.size()) {const auto n=::write(fd,data.data()+offset,data.size()-offset);if(n<=0){::close(fd);throw std::runtime_error("Mille report write failed");}offset+=n;}
  ::close(fd);
}

inline void replaceJson(const std::filesystem::path& path, const nlohmann::json& value) {
  auto temporary = path.string() + ".partial";
  save(temporary, value);
  std::filesystem::rename(temporary, path);
}

#ifdef TELESCOPE_MILLE_ZMQ
  struct VersionBatch {
    std::weak_ptr<const ::telescope::GeometryAlignmentService::Snapshot> snapshot;
    std::size_t ordinal{};
    std::string stem;
    std::unique_ptr<MilleRecordOutput> writer;
    nlohmann::json events=nlohmann::json::array();
  };

  // A receipt is the commit point. Never expose it before the closed, checked binary.
  inline void publish(VersionBatch& batch, std::size_t acceptedTracksPerBatch,
                      nlohmann::json metadata) {
    batch.writer->finish();
    batch.writer.reset();
    const auto partial=batch.stem+".partial.dat";
    if(eic::telescope::streaming::mille::inspectMilleFile(partial,true)!=batch.events.size())
      throw std::runtime_error("Versioned Mille output record count mismatch");
    const bool complete=batch.events.size()==acceptedTracksPerBatch;
    const auto binary=batch.stem+(complete?".mille.dat":".incomplete.mille.dat");
    const auto receipt=batch.stem+(complete?".complete.json":".incomplete.json");
    const auto pendingReceipt=receipt+".partial";
    std::filesystem::create_hard_link(partial,binary);
    metadata.update({{"batch_sequence",batch.ordinal},{"pede_eligible",complete},
                     {"accepted_tracks",batch.events.size()},{"mille",binary},
                     {"model_sha256",TELESCOPE_MILLE_MODEL_SHA},{"events",batch.events}});
    if (metadata.contains("snapshot_sha256")) {
      metadata["binary_sha256"] = ::telescope::alignmentFileDigest(binary);
    }
    save(pendingReceipt, metadata);
    std::filesystem::create_hard_link(pendingReceipt,receipt);
    std::filesystem::remove(pendingReceipt);
    std::filesystem::remove(partial);
  }

#endif
} // namespace eicrecon::telescope::versioned
