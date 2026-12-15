#pragma once

#include <nlohmann/json.hpp>

#include <fcntl.h>
#include <fstream>
#include <stdexcept>
#include <string>
#include <unistd.h>

namespace eicrecon::telescope {

class EventAuditJournal {
public:
  void open(const std::string& path) {
    const int fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0644);
    if (fd < 0) {
      throw std::runtime_error("Event audit journal requires a new path: " + path);
    }
    ::close(fd);
    stream_.exceptions(std::ios::badbit | std::ios::failbit);
    stream_.open(path, std::ios::app);
  }

  bool isOpen() const { return stream_.is_open(); }

  void append(const nlohmann::json& event) {
    stream_ << event.dump() << '\n';
    stream_.flush();
  }

  void close() { stream_.close(); }

private:
  std::ofstream stream_;
};

} // namespace eicrecon::telescope
