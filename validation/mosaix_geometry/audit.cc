// One-plane fixture: separate conversion and navigation results.
#include <algorithms/tracking/ActsGeometryProvider.h>
#include <Acts/Propagator/Navigator.hpp>
#include <DD4hep/Detector.h>
#include <DD4hep/Segmentations.h>
#include <DDRec/CellIDPositionConverter.h>
#include <TGeoBBox.h>
#include <TGeoManager.h>
#include <TGeoTube.h>
#include <TObjArray.h>
#include <nlohmann/json.hpp>
#include <spdlog/sinks/stdout_color_sinks.h>

#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <stdexcept>
#include <vector>

using Json = nlohmann::json;
using Vector = Acts::Vector3;
constexpr double tolerance = 1e-8; // mm or dimensionless for basis checks

void require(bool condition, const char* message) {
  if (!condition) throw std::runtime_error(message);
}

Json coordinates(const Vector& v) {
  return {v.x(), v.y(), v.z()};
}

Vector millimeters(const dd4hep::Position& p) {
  return Vector(p.x(), p.y(), p.z()) / dd4hep::mm;
}

int main(int argc, char** argv) {
  if (argc != 3 || std::filesystem::exists(argv[2])) {
    std::cerr << "Usage: MosaixGeometryAudit XML NEW_JSON\n";
    return 64;
  }
  Json report = {{"tiles", Json::array()}, {"rays", Json::array()},
                 {"conversion_passed", false}, {"navigation_passed", false}};
  try {
    auto& detector = dd4hep::Detector::getInstance();
    detector.fromXML(argv[1]);
    detector.apply("DD4hepVolumeManager", 0, nullptr);
    dd4hep::rec::CellIDPositionConverter converter(detector);
    const auto segmentation = detector.readout("MosaixFixtureHits").segmentation();
    auto logger = spdlog::stdout_color_mt("mosaix_geometry");
    ActsGeometryProvider provider;
    provider.initialize(&detector, "", logger, logger);
    const auto& ctx = provider.getActsGeometryContext();
    require(provider.trackingGeometry() != nullptr && provider.surfaceMap().size() == 12,
            "Expected 12 sensitive ACTS surfaces");
    std::map<std::uint64_t, int> surfaceTiles;
    std::set<std::uint64_t> volumeIds;
    std::set<std::string> paths;
    std::vector<Vector> centers;
    std::vector<Vector> columnAxes;
    for (int tile = 0; tile < 12; ++tile) {
      const std::uint64_t base = 201ULL | (1ULL << 17) | (std::uint64_t(tile + 1) << 23);
      const auto* volume = converter.findContext(base);
      require(volume && volume->identifier == base, "Missing exact VolumeID");
      const auto sensor = volume->element;
      const auto module = sensor.parent();
      const auto layer = module.parent();
      require(sensor.volume().isSensitive() && module.children().size() == 12 &&
                  !module.volume().isSensitive() && !layer.volume().isSensitive() &&
                  layer.children().size() == 1,
              "Unexpected sensitive DetElement hierarchy");
      const auto* box = dynamic_cast<TGeoBBox*>(sensor.volume().solid().ptr());
      const auto* moduleBox = dynamic_cast<TGeoBBox*>(module.volume().solid().ptr());
      const auto* tube = dynamic_cast<TGeoTube*>(layer.volume().solid().ptr());
      require(box && moduleBox && tube && module.volume().ptr()->GetNdaughters() == 12,
              "Expected a tube layer, box module and 12 physical tiles");
      require(volumeIds.insert(base).second && paths.insert(sensor.path()).second,
              "Duplicate VolumeID or DetElement path");
      const auto* surface = provider.surfaceMap().at(base);
      require(surfaceTiles.emplace(surface->geometryId().value(), tile).second,
              "Duplicate ACTS GeometryIdentifier");

      const Vector center = millimeters(volume->localToWorld({0, 0, 0}));
      const Vector col = millimeters(volume->localToWorld({dd4hep::mm, 0, 0})) - center;
      const Vector row = millimeters(volume->localToWorld({0, dd4hep::mm, 0})) - center;
      const Vector normal = millimeters(volume->localToWorld({0, 0, dd4hep::mm})) - center;
      const auto transform = surface->localToGlobalTransform(ctx);
      const double hx = box->GetDX() / dd4hep::mm;
      const double hy = box->GetDY() / dd4hep::mm;
      require(std::abs(hx - 1.7784) < tolerance && std::abs(hy - 4.6176) < tolerance &&
                  std::abs(box->GetDZ() / dd4hep::mm - 0.025) < tolerance,
              "Incorrect sensitive box dimensions");
      require((center - transform.translation()).norm() < tolerance &&
                  (col - transform.linear().col(0)).norm() < tolerance &&
                  (row - transform.linear().col(1)).norm() < tolerance &&
                  (normal - transform.linear().col(2)).norm() < tolerance,
              "ACTS local basis differs from fixture DD4hep XY basis");
      for (double x : {-1., 1.}) {
        for (double y : {-1., 1.}) {
          require(surface->insideBounds({x * (hx - 0.001), y * (hy - 0.001)}, Acts::BoundaryTolerance::None()) &&
                      !surface->insideBounds({x * (hx + 0.001), y * (hy - 0.001)}, Acts::BoundaryTolerance::None()) &&
                      !surface->insideBounds({x * (hx - 0.001), y * (hy + 0.001)}, Acts::BoundaryTolerance::None()),
                  "ACTS sensitive bounds differ from tile");
        }
      }
      Json cells = Json::array();
      for (const int column : {0, 78, 155}) {
        for (const int r : {0, 222, 443}) {
          const std::uint64_t cell = base | (std::uint64_t(column) << 32) | (std::uint64_t(r) << 40);
          const auto pixel = segmentation.position(cell);
          require((millimeters(pixel) - Vector((column - 77.5) * .0228, (r - 221.5) * .0208, 0)).norm() <
                      tolerance, "Unexpected segmented pixel center");
          const auto global = volume->localToWorld(pixel);
          const auto* pixelVolume = converter.findContext(cell);
          require(pixelVolume && pixelVolume->identifier == base &&
                      segmentation.cellID(pixel, global, base) == cell &&
                      (millimeters(converter.position(cell)) - millimeters(global)).norm() < tolerance,
                  "CellID, position or Volume Context does not round-trip");
          cells.push_back(cell);
        }
      }
      report["tiles"].push_back({{"tile", tile}, {"volume_id", base}, {"cell_ids", cells},
                                 {"geometry_id", surface->geometryId().value()}, {"path", sensor.path()},
                                 {"center", coordinates(center)}, {"column", coordinates(col)},
                                 {"row", coordinates(row)}, {"normal", coordinates(normal)}});
      centers.push_back(center);
      columnAxes.push_back(col);
    }

    // TGeo reports both sibling overlaps and daughter extrusions.
    gGeoManager->CheckOverlaps(1e-7);
    const auto* overlaps = gGeoManager->GetListOfOverlaps();
    report["overlaps_or_extrusions"] = overlaps ? overlaps->GetEntriesFast() : 0;
    require(!overlaps || overlaps->GetEntriesFast() == 0, "TGeo overlap or extrusion");
    report["sensitive_volumes"] = volumeIds.size();
    report["sensitive_detelements"] = paths.size();
    report["sensitive_surfaces"] = surfaceTiles.size();
    report["conversion_passed"] = true;

    Acts::Navigator::Config cfg;
    cfg.trackingGeometry = provider.trackingGeometry();
    cfg.resolveSensitive = true;
    cfg.resolveMaterial = false;
    cfg.resolvePassive = false;
    Acts::Navigator navigator(cfg);
    auto ray = [&](const std::string& name, const Vector& crossing, const std::vector<int>& expected) {
      const Vector direction = Vector::UnitX();
      Vector position = crossing - 1. * direction;
      auto state = navigator.makeState(Acts::Navigator::Options(ctx));
      const auto initialized = navigator.initialize(state, position, direction, Acts::Direction::Forward());
      if (!initialized.ok()) {
        report["rays"].push_back({{"name", name}, {"expected", expected}, {"passed", false},
                                  {"initialization_error", initialized.error().message()}});
        return false;
      }
      std::vector<int> hits;
      bool terminated = false;
      for (unsigned step = 0; step < 1000; ++step) {
        const auto target = navigator.nextTarget(state, position, direction);
        if (target.isNone()) {
          terminated = true;
          break;
        }
        position = target.intersection().position();
        const auto found = surfaceTiles.find(target.surface().geometryId().value());
        if (found != surfaceTiles.end()) hits.push_back(found->second);
        navigator.handleSurfaceReached(state, position, direction, target.surface());
      }
      const bool passed = terminated && navigator.endOfWorldReached(state) && hits == expected;
      report["rays"].push_back({{"name", name}, {"expected", expected}, {"hits", hits}, {"passed", passed}});
      return passed;
    };
    bool navigationPassed = true;
    for (int tile = 0; tile < 12; ++tile) {
      navigationPassed &= ray("center_" + std::to_string(tile), centers.at(tile), {tile});
      navigationPassed &= ray("edge_" + std::to_string(tile),
                              centers.at(tile) + 1.7774 * columnAxes.at(tile), {tile});
    }
    navigationPassed &= ray("column_gap", (centers.at(0) + centers.at(1)) / 2., {});
    navigationPassed &= ray("row_gap", (centers.at(0) + centers.at(6)) / 2., {});
    report["navigation_passed"] = navigationPassed;
  } catch (const std::exception& error) {
    report["error"] = error.what();
    std::cerr << error.what() << '\n';
  }
  std::ofstream output(argv[2]);
  output << report.dump(2) << '\n';
  return output && report["conversion_passed"] == true && report["navigation_passed"] == true ? 0 : 1;
}
