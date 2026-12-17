// Six-plane MOSAIX alignment, one official double precision record per selected track.
#include "AlignmentContextFactory.h"
#include "MilleRecordOutput.h"
#include "NativeMilleModel.h"
#include "MosaixCellID.h"

#include <ActsExamples/EventData/IndexSourceLink.hpp>
#include <ActsExamples/EventData/Track.hpp>
#include <DDRec/CellIDPositionConverter.h>
#include <JANA/JApplication.h>
#include <JANA/JEventProcessor.h>
#include <Mille/MilleRecord.h>
#include <algorithms/geo.h>
#include <edm4eic/Measurement2DCollection.h>
#include <nlohmann/json.hpp>
#include <podio/Frame.h>
#include <services/geometry/acts/ACTSGeo_service.h>

#include <array>
#include <filesystem>
#include <fstream>
#include <map>
#include <mutex>
#include <set>

namespace eicrecon::telescope {
namespace {
using Json = nlohmann::json;
using Alignment = ::telescope::GeometryAlignmentService;

template<class Derived>
Json matrix(const Eigen::MatrixBase<Derived>& m) {
  Json result = Json::array();
  for (int i = 0; i < m.rows(); ++i) {
    Json row = Json::array();
    for (int j = 0; j < m.cols(); ++j) row.push_back(m(i,j));
    result.push_back(std::move(row));
  }
  return result;
}

// NativeEquation columns: global X,Y,Z (mm), then rotations X,Y,Z (rad).
struct Parameter {
  int column;
  const char* name;
  int label(int layer) const { return 800000 + 100 * layer + column + 1; }
};
constexpr std::array parameters{Parameter{1, "global_y"}, Parameter{2, "global_z"}};

struct Sensor {
  int layer, tile;
  const Acts::Surface* surface;
  std::vector<int> labels;
};

struct Batch {
  std::unique_ptr<MilleRecordOutput> writer;
  uint64_t count = 0;
};

struct Row {
  double residual;
  std::vector<double> local, global;
  std::vector<int> labels;
};

class MosaixMilleProcessor final : public JEventProcessor {
  std::filesystem::path directory;
  bool diagnostics;
  std::mutex mutex;
  std::map<uint64_t, Sensor> sensors;
  std::map<Alignment::Version, Batch> batches;
  std::ofstream journal;

  void initializeSensors(const ActsGeometryProvider& geometry) {
    requireDeterministicGeometry(geometry);
    const auto& geo = algorithms::GeoSvc::instance();
    const auto* decoder = geo.detector()->readout("MosaixHits").idSpec().decoder();
    const auto converter = geo.cellIDPositionConverter();
    std::set<uint64_t> surfaces;
    Json mapping = Json::array();
    for (int layer = 0; layer < 6; ++layer) {
      for (int tile = 0; tile < 12; ++tile) {
        const auto id = eic::telescope::streaming::mosaixCellID(layer, tile, 0, 0);
        const auto* volume = converter->findContext(id);
        if (!volume || volume->identifier != id || decoder->get(id, "layer") != layer ||
            decoder->get(id, "sensor") != tile + 1)
          throw std::runtime_error("MOSAIX DD4hep volume/CellID mismatch");
        const auto* surface = geometry.surfaceMap().at(id);
        if (!surface || !surfaces.insert(surface->geometryId().value()).second)
          throw std::runtime_error("Missing or duplicate MOSAIX ACTS surface");
        Sensor sensor{layer, tile, surface, {}};
        Json labels = Json::object();
        if (layer != 0 && layer != 5) {
          for (const auto& p : parameters) {
            sensor.labels.push_back(p.label(layer));
            labels[p.name] = p.label(layer);
          }
        }
        sensors.emplace(id, sensor);
        mapping.push_back({{"layer", layer}, {"tile", tile}, {"volume", id},
                           {"surface", surface->geometryId().value()}, {"labels", labels}});
      }
    }
    std::ofstream output;
    output.exceptions(std::ios::failbit | std::ios::badbit);
    output.open(directory / "surfaces.json");
    output << mapping.dump(2) << '\n';
    output.close();
  }

  template<class Track>
  void writeTrack(const Track& track, const edm4eic::Measurement2DCollection& measurements,
                  const ActsGeometryProvider& geometry, const ::telescope::EventAlignmentContext& context,
                  const MilleRecordMetadata& metadata, Json& report) {
    const auto& gctx = context.geometry;
    const auto converter = algorithms::GeoSvc::instance().cellIDPositionConverter();
    // Use L0 as the common local reference, independent of trajectory storage order.
    std::map<int, ActsExamples::ConstTrackStateProxy> states;
    for (const auto state : track.trackStatesReversed()) {
      if (!state.typeFlags().isMeasurement()) continue;
      const auto link = state.getUncalibratedSourceLink().template get<ActsExamples::IndexSourceLink>();
      const auto measurement = measurements.at(link.index());
      const auto cell = measurement.getHits()[0].getCellID();
      const auto* volume = converter->findContext(cell);
      if (!volume) throw std::runtime_error("Missing MOSAIX volume");
      const auto& sensor = sensors.at(volume->identifier);
      if (sensor.surface != &state.referenceSurface() ||
          link.geometryId() != sensor.surface->geometryId() ||
          measurement.getSurface() != link.geometryId().value() ||
          !states.emplace(sensor.layer, state).second)
        throw std::runtime_error("Inconsistent MOSAIX track, measurement or surface");
    }
    if (states.size() != 6 || track.nOutliers() != 0)
      throw std::runtime_error("Invalid MOSAIX alignment selection");
    const auto& first = states.at(0);
    Acts::BoundTrackParameters reference(first.referenceSurface().getSharedPtr(), first.smoothed(),
                                         first.smoothedCovariance(), track.particleHypothesis());
    if (diagnostics) report["reference"] = matrix(reference.parameters().head<4>());
    std::vector<Row> rows;
    for (const auto& [layer, state] : states) {
      const auto link = state.getUncalibratedSourceLink().get<ActsExamples::IndexSourceLink>();
      const auto measurement = measurements.at(link.index());
      const auto cell = measurement.getHits()[0].getCellID();
      const auto& sensor = sensors.at(converter->findContext(cell)->identifier);
      const auto& surface = *sensor.surface;
      const auto projector = state.projectorSubspaceHelper<2>().projector();
      if (!projector.isApprox(Acts::Matrix<2,6>::Identity()))
        throw std::runtime_error("MOSAIX Mille requires loc0/loc1 measurements");
      const auto loc = measurement.getLoc();
      const Acts::Vector2 measured(loc.a, loc.b);
      const auto cov = measurement.getCovariance();
      Acts::SquareMatrix2 covariance;
      covariance << cov.xx, cov.xy, cov.xy, cov.yy;
      if (!covariance.allFinite() || !covariance.isApprox(state.calibratedCovariance<2>()) ||
          !measured.isApprox(state.calibrated<2>()))
        throw std::runtime_error("MOSAIX EDM/ACTS measurement mismatch");
      Eigen::LLT<Acts::SquareMatrix2> factor(covariance);
      if (factor.info() != Eigen::Success) throw std::runtime_error("Invalid MOSAIX covariance");
      const Acts::SquareMatrix2 w = factor.matrixL().solve(Acts::SquareMatrix2::Identity());
      const auto eq = nativeEquation(geometry, reference, surface, gctx);
      const Acts::Vector2 residual = w * (measured - eq.prediction);
      const Acts::Matrix<2,4> local = w * eq.local;
      const Acts::Matrix<2,6> global = w * eq.global;
      if (!residual.allFinite() || !local.allFinite() || !global.allFinite())
        throw std::runtime_error("Non-finite MOSAIX equation");
      for (int i = 0; i < 2; ++i) {
        Row row{residual[i], {}, {}, sensor.labels};
        for (int j = 0; j < 4; ++j) row.local.push_back(local(i,j));
        if (!sensor.labels.empty())
          for (const auto& p : parameters) row.global.push_back(global(i,p.column));
        rows.push_back(std::move(row));
      }
      if (diagnostics) report["equations"].push_back({
          {"layer", layer}, {"tile", sensor.tile}, {"cell", cell}, {"source", link.index()},
          {"surface", surface.geometryId().value()}, {"transform", matrix(surface.localToGlobalTransform(gctx).matrix())},
          {"measurement", matrix(measured)}, {"covariance", matrix(covariance)},
          {"prediction", matrix(eq.prediction)}, {"local", matrix(eq.local)}, {"global", matrix(eq.global)}});
    }
    auto& batch = batches[context.version];
    if (!batch.writer)
      batch.writer = makeFileMilleRecordOutput((directory / ("v" + std::to_string(context.version) + ".bin")).string());
    auto& record = batch.writer->beginRecord(metadata);
    const std::vector<unsigned> indices{1,2,3,4};
    for (const auto& row : rows)
      record.addData(row.residual, 1., indices, row.local, row.labels, row.global);
    batch.writer->commitRecord(rows.size());
    report["record"] = batch.count++;
  }

public:
  MosaixMilleProcessor(std::string path, bool audit) : directory(path), diagnostics(audit) {
    SetLevel(JEventLevel::PhysicsEvent);
    if (path.empty() || !std::filesystem::create_directory(directory))
      throw std::runtime_error("MosaixMille:output must name a new directory");
    journal.exceptions(std::ios::badbit | std::ios::failbit);
    journal.open(directory / "events.jsonl");
  }

  void Process(const std::shared_ptr<const JEvent>& event) override {
    const auto* tracks = event->GetSingle<Acts::ConstVectorTrackContainer>("MosaixAlignmentActsTracks");
    const auto* states = event->GetSingle<Acts::ConstVectorMultiTrajectory>("MosaixAlignmentActsStates");
    const auto* measurements = event->GetCollection<edm4eic::Measurement2D>("MosaixMeasurements");
    const auto* context = event->GetSingle<::telescope::EventAlignmentContext>("TelescopeAlignment");
    const auto* snapshot = context->geometry.maybeGet<Alignment::SnapshotPtr>();
    const auto* assignment = event->GetParent(JEventLevel::Timeslice).GetSingle<Alignment::Assignment>(
        ::telescope::kMosaixAlignmentAssignment);
    const auto meta = Json::parse(event->GetSingle<podio::Frame>()->getParameter<std::string>("MosaixPhysicsEvent").value());
    if (!snapshot || !*snapshot || assignment->snapshot != *snapshot ||
        (*snapshot)->version != context->version || context->sequence != assignment->sequence ||
        meta.at("alignmentVersion") != context->version || meta.at("inputSequence") != context->sequence)
      throw std::runtime_error("MOSAIX alignment snapshot mismatch");

    const auto geometry = GetApplication()->GetService<ACTSGeo_service>()->actsGeoProvider();
    const Acts::TrackContainer container(*tracks, *states);
    const MilleRecordMetadata metadata{static_cast<uint64_t>(event->GetRunNumber()), event->GetEventNumber()};
    Json entry = {{"run", metadata.runNumber}, {"tf", meta.at("tfID")}, {"event", meta.at("eventID")},
                  {"sequence", context->sequence}, {"version", context->version}, {"tracks", Json::array()}};
    std::lock_guard lock(mutex);
    if (sensors.empty()) initializeSensors(*geometry);
    for (const auto& [id, transform] : (*snapshot)->correction)
      if (!sensors.at(id).surface->localToGlobalTransform(context->geometry).isApprox(transform))
        throw std::runtime_error("MOSAIX surface does not apply the assigned correction");
    for (const auto track : container) {
      Json report = {{"track", track.index()}};
      writeTrack(track, *measurements, *geometry, *context, metadata, report);
      entry["tracks"].push_back(std::move(report));
    }
    journal << entry.dump() << '\n';
  }

  void Finish() override {
    for (auto& [version, batch] : batches) batch.writer->finish();
    journal.close();
  }
};
}
}

extern "C" void InitPlugin(JApplication* app) {
  InitJANAPlugin(app);
  std::string path;
  bool diagnostics = false;
  app->SetDefaultParameter("MosaixMille:output", path, "New directory for versioned MOSAIX Mille files");
  app->SetDefaultParameter("MosaixMille:diagnostics", diagnostics, "Include native equations in events.jsonl");
  app->Add(new eicrecon::telescope::MosaixMilleProcessor(path, diagnostics));
}
