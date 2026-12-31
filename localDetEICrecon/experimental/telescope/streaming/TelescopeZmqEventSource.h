#pragma once

#include <vector>

#include "../alignment/AlignedDD4hepDetectorElement.h"

#include <JANA/JEventSource.h>
#include <nlohmann/json.hpp>
#include <JANA/JEventSourceGeneratorT.h>

#include <cstdint>
#include <deque>
#include <filesystem>
#include <memory>
#include <string>
#include <unordered_map>

class JApplication;

class TelescopeZmqEventSource final : public JEventSource {
public:
  TelescopeZmqEventSource(
      std::string resourceName, JApplication *application,
      std::unique_ptr<telescope::GeometryAlignmentService> alignment = nullptr);
  ~TelescopeZmqEventSource() override;

  void Open() override;
  void Close() override;
  void FinishEvent(JEvent &event) override;
  Result Emit(JEvent &event) override;

  static std::string GetDescription();

private:
  class ReceiverWorker;

  bool m_mxtf{};
  Parameter<std::string> m_auditFile{this, "mxtf_audit", "", "MXTF lifecycle journal"};
  Parameter<std::string> m_controlDir{this, "mxtf_control", "", "Run-local MXTF admission control"};
  Parameter<std::string> m_replayDirectory{
      this, "replay_directory", "", "New receiver-owned directory for admitted MXTFs (empty disables replay)"};
  Parameter<std::uint32_t> m_wireSegmentTFs{
      this, "wire_segment_tfs", 1024, "TFs per releasable MXTF segment (0 keeps one wire.jsonl)"};
  class Journal;
  std::unique_ptr<Journal> m_journal;
  Parameter<std::uint32_t> m_runNumber{
      this, "run_number", 0, "MXTF EventHeader run number"};
  Parameter<std::uint64_t> m_windowPs{
      this, "integration_window_ps", 50'000'000, "MXTF integration window width in ps"};
  Parameter<int> m_timeoutMs{
      this, "timeout_ms", 250,
      "ZeroMQ receive-poll and empty-FIFO retry interval in milliseconds"};
  Parameter<std::uint64_t> m_maxPayloadBytes{
      this, "max_payload_bytes", 64ULL * 1024ULL * 1024ULL,
      "Maximum accepted FlatBuffers payload size"};
  Parameter<int> m_highWaterMark{this, "high_water_mark", 10,
                                 "ZeroMQ receive high-water mark"};
  Parameter<std::string> m_readyFile{
      this, "ready_file", "",
      "New JSON receipt published after the ZeroMQ receiver has bound"};
  Parameter<std::string> m_eosFile{
      this, "eos_file", "",
      "New JSON receipt published after all DATA preceding EOS were emitted"};
  Parameter<std::string> m_progressFile{
      this, "progress_file", "",
      "Atomically replaced JSON telemetry for successfully emitted DATA"};
  Parameter<int> m_progressIntervalEvents{
      this, "progress_interval_events", 100,
      "Progress telemetry update interval; the first DATA and EOS are always published"};
  Parameter<std::string> m_runId{
      this, "run_id", "",
      "Run Control identity included in receiver receipts"};
  Parameter<std::string> m_advertisedEndpoint{
      this, "advertised_endpoint", "",
      "Sender-visible endpoint recorded separately from the bind endpoint"};

  Parameter<std::uint64_t> m_alignmentVolume{
      this, "alignment_volume", 0, "Sensor volume for the known correction"};
  Parameter<std::uint64_t> m_alignmentBoundary{
      this, "alignment_first_sequence", 0, "First DATA sequence using the known correction"};
  Parameter<double> m_alignmentY{
      this, "alignment_global_y_mm", 0., "Known sensor Global Y translation in mm"};
  Parameter<std::string> m_alignmentPlan{
      this, "alignment_plan", "", "JSON array of ordered rigid sensor corrections"};
  Parameter<std::string> m_alignmentMailbox{
      this, "alignment_mailbox", "", "New run-specific directory for validated alignment candidates"};
  Parameter<bool> m_measured{this, "mosaix_measured", false, "Require measured MOSAIX quality decisions on MXTF"};
  Parameter<bool> m_simulation{this, "mosaix_simulation", false, "Enable manually approved MOSAIX simulation updates"};
  Parameter<bool> m_allowWarnings{this, "allow_simulation_warning", false, "Permit explicitly approved Pede status 1 in simulation"};
  Parameter<std::string> m_qualityPolicy{this, "mosaix_quality_policy", "",
      "Opt in to MOSAIX quality approval with this pinned JSON policy"};
  std::string m_policyHash;
  bool m_managed = false;
  struct SavedGeometry {
    telescope::SensorTransforms transforms;
    nlohmann::json cumulative, rotations;
    std::string hash;
  };
  std::vector<SavedGeometry> m_history;
  void restoreMosaix(const nlohmann::json& request, telescope::SensorTransforms& transforms);
  std::filesystem::path m_mailboxPath, m_batchesPath;
  nlohmann::json m_active, m_approved;
  uint64_t m_rejections = 0;
  void publishMosaixState(uint64_t sequence);
  nlohmann::json m_alignmentIdentity;
  telescope::SensorTransforms m_liveTransforms;
  void pollValidatedAlignment(std::uint64_t sequence);
  struct AlignmentUpdate {
    std::uint64_t firstSequence;
    telescope::SensorTransforms transforms;
  };
  std::deque<AlignmentUpdate> m_alignmentUpdates;
  std::uint64_t m_alignmentVersion{};
  std::unique_ptr<telescope::GeometryAlignmentService> m_alignment;

  std::unique_ptr<ReceiverWorker> m_receiver;
  std::string m_endpoint;
  std::string m_protocol;
  std::filesystem::path m_readyPath;
  std::filesystem::path m_eosPath;
  std::filesystem::path m_progressPath;
  std::unordered_map<std::string, std::string> m_collectionTypes;
  std::uint64_t m_dataMessagesEmitted{};
  std::uint64_t m_lastStreamId{};
  std::uint64_t m_lastDataSequence{};
  std::uint64_t m_lastEventNumber{};
  std::uint64_t m_lastRunNumber{};
  bool m_haveLastData{};
  bool m_finished{};
};

template <>
double JEventSourceGeneratorT<TelescopeZmqEventSource>::CheckOpenable(
    std::string resourceName);
