// MOSAIX fixture: separate conversion and navigation results.
#include <algorithms/tracking/ActsGeometryProvider.h>
#include <Acts/Propagator/Navigator.hpp>
#include <DD4hep/Detector.h>
#include <DD4hep/IDDescriptor.h>
#include <DDSegmentation/BitFieldCoder.h>
#include <DD4hep/Segmentations.h>
#include <DD4hep/Volumes.h>
#include <DDRec/CellIDPositionConverter.h>
#include <TGeoBBox.h>
#include <TGeoManager.h>
#include <TGeoMatrix.h>
#include <TGeoNode.h>
#include <TGeoTube.h>
#include <TObjArray.h>
#include <nlohmann/json.hpp>
#include <spdlog/sinks/stdout_color_sinks.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <stdexcept>
#include <vector>

#include "navigation.hh"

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

namespace {

constexpr int tileCount = 12;
constexpr int columnCount = 156;
constexpr int rowCount = 444;
constexpr std::uint64_t volumeMask = (1ULL << 27) - 1;

struct PixelAddress {
  int layer;
  int tile;
  int column;
  int row;
  bool operator==(const PixelAddress&) const = default;
};

std::uint64_t encode(PixelAddress pixel, int layers) {
  if (pixel.layer < 0 || pixel.layer >= layers || pixel.tile < 0 || pixel.tile >= tileCount ||
      pixel.column < 0 || pixel.column >= columnCount || pixel.row < 0 || pixel.row >= rowCount) {
    throw std::out_of_range("Invalid MOSAIX logical address");
  }
  return 201ULL | (std::uint64_t(pixel.layer) << 11) | (1ULL << 17) |
         (std::uint64_t(pixel.tile + 1) << 23) | (std::uint64_t(pixel.column) << 32) |
         (std::uint64_t(pixel.row) << 40);
}

PixelAddress decode(std::uint64_t cell, int layers) {
  const PixelAddress pixel{int((cell >> 11) & 63), int((cell >> 23) & 15) - 1,
                           int((cell >> 32) & 255), int((cell >> 40) & 511)};
  // Rebuilding also validates the detector, module, unsigned field ranges and reserved bits.
  if (encode(pixel, layers) != cell) throw std::out_of_range("Invalid MOSAIX encoded CellID");
  return pixel;
}

Json auditBitFields(const dd4hep::DDSegmentation::BitFieldCoder& coder, int layers) {
  const auto layerField = coder.index("layer");
  const auto sensorField = coder.index("sensor");
  const auto columnField = coder.index("column");
  const auto rowField = coder.index("row");
  std::uint64_t count = 0;
  for (int layer = 0; layer < layers; ++layer) {
    for (int tile = 0; tile < tileCount; ++tile) {
      const auto volume = encode({layer, tile, 0, 0}, layers);
      require(coder.get(volume, "system") == 201 && coder.get(volume, "barrel") == 0 &&
                  coder.get(volume, "module") == 1 && coder.get(volume, layerField) == layer &&
                  coder.get(volume, sensorField) == tile + 1,
              "DD4hep VolumeID descriptor disagrees with the fixture contract");
      for (int column = 0; column < columnCount; ++column) {
        for (int row = 0; row < rowCount; ++row) {
          const PixelAddress address{layer, tile, column, row};
          const auto cell = encode(address, layers);
          require(decode(cell, layers) == address && coder.get(cell, columnField) == column &&
                      coder.get(cell, rowField) == row && (cell & volumeMask) == volume,
                  "Logical address or DD4hep bit field did not round-trip");
          auto encoded = volume;
          coder.set(encoded, columnField, column);
          coder.set(encoded, rowField, row);
          require(encoded == cell, "DD4hep encoded a different CellID");
          ++count;
        }
      }
    }
  }
  const std::array<PixelAddress, 8> outside{{
      {-1, 0, 0, 0}, {layers, 0, 0, 0}, {0, -1, 0, 0}, {0, tileCount, 0, 0},
      {0, 0, -1, 0}, {0, 0, columnCount, 0}, {0, 0, 0, -1}, {0, 0, 0, rowCount}}};
  for (const auto pixel : outside) {
    bool rejected = false;
    try {
      encode(pixel, layers);
    } catch (const std::out_of_range&) {
      rejected = true;
    }
    require(rejected, "Out-of-range logical address was accepted");
  }
  const auto base = encode({0, 0, 0, 0}, layers);
  const std::array<std::uint64_t, 10> invalid{{
      base | (std::uint64_t(layers) << 11),
      base & ~(1ULL << 23),
      (base & ~(1ULL << 23)) | (13ULL << 23),
      base | (std::uint64_t(columnCount) << 32),
      base | (std::uint64_t(rowCount) << 40),
      base ^ 1ULL, base | (1ULL << 8), base ^ (1ULL << 17),
      base | (1ULL << 27), base | (1ULL << 49)}};
  for (const auto cell : invalid) {
    bool rejected = false;
    try {
      decode(cell, layers);
    } catch (const std::out_of_range&) {
      rejected = true;
    }
    require(rejected, "Invalid encoded CellID was accepted");
  }
  return {{"round_tripped_pixels", count}, {"invalid_addresses_rejected", outside.size()},
          {"invalid_cell_ids_rejected", invalid.size()}};
}

std::size_t countSensitivePlacements(TGeoVolume* volume) {
  std::size_t count = dd4hep::Volume(volume).isSensitive() ? 1 : 0;
  for (int index = 0; index < volume->GetNdaughters(); ++index) {
    count += countSensitivePlacements(volume->GetNode(index)->GetVolume());
  }
  return count;
}

Vector boxHalfSize(const TGeoBBox& box) {
  return Vector(box.GetDX(), box.GetDY(), box.GetDZ()) / dd4hep::mm;
}

template <typename Callback>
void eachCorner(const Vector& half, Callback callback) {
  for (double x : {-1., 1.}) {
    for (double y : {-1., 1.}) {
      for (double z : {-1., 1.}) callback(Vector(x * half.x(), y * half.y(), z * half.z()));
    }
  }
}

Vector inParent(const TGeoMatrix& placement, const Vector& childMm) {
  const Vector child = childMm * dd4hep::mm;
  Vector parent;
  placement.LocalToMaster(child.data(), parent.data());
  return parent / dd4hep::mm;
}

Vector tileClearance(const dd4hep::DetElement& sensor, const Vector& tileHalf,
                     const Vector& moduleHalf) {
  Vector farthest = Vector::Zero();
  eachCorner(tileHalf, [&](const Vector& corner) {
    farthest = farthest.cwiseMax(inParent(*sensor.placement().ptr()->GetMatrix(), corner).cwiseAbs());
  });
  const Vector clearance = moduleHalf - farthest;
  require(clearance.allFinite() && clearance.minCoeff() >= -tolerance,
          "Sensitive Tile protrudes from Air module");
  return clearance;
}

Json auditLayer(int number, const dd4hep::DetElement& layer, const dd4hep::DetElement& module,
                const TGeoTube& tube, const Vector& moduleHalf, const Vector& worldHalf,
                double previousOuter) {
  const auto& layerToWorld = layer.nominal().worldTransformation();
  require(inParent(layerToWorld, Vector::Zero()).isZero(tolerance) &&
              (inParent(layerToWorld, Vector::UnitX()) - Vector::UnitX()).isZero(tolerance) &&
              (inParent(layerToWorld, Vector::UnitY()) - Vector::UnitY()).isZero(tolerance) &&
              (inParent(layerToWorld, Vector::UnitZ()) - Vector::UnitZ()).isZero(tolerance),
          "Expected concentric fixture Tube envelopes in the world frame");
  const double inner = tube.GetRmin() / dd4hep::mm;
  const double outer = tube.GetRmax() / dd4hep::mm;
  const double halfZ = tube.GetDz() / dd4hep::mm;
  require(std::isfinite(inner) && std::isfinite(outer) && std::isfinite(halfZ) &&
              inner >= previousOuter && outer > inner && halfZ > 0.,
          "Invalid or overlapping adjacent Layer envelopes");
  const Vector worldClearance = worldHalf - Vector(outer, outer, halfZ);
  require(worldClearance.minCoeff() >= -tolerance, "Layer envelope protrudes from world");
  const auto& placement = *module.placement().ptr()->GetMatrix();
  Vector minimum = inParent(placement, Vector::Zero());
  Vector maximum = minimum;
  double maxRadius = 0.;
  eachCorner(moduleHalf, [&](const Vector& corner) {
    const Vector point = inParent(placement, corner);
    minimum = minimum.cwiseMin(point);
    maximum = maximum.cwiseMax(point);
    maxRadius = std::max(maxRadius, std::hypot(point.x(), point.y()));
  });
  // Bounding rectangle gives a conservative lower radius for the whole solid.
  const double minRadius = std::hypot(std::clamp(0., minimum.x(), maximum.x()),
                                      std::clamp(0., minimum.y(), maximum.y()));
  const Vector clearance(minRadius - inner, outer - maxRadius,
                         halfZ - std::max(std::abs(minimum.z()), std::abs(maximum.z())));
  require(clearance.allFinite() && clearance.minCoeff() >= -tolerance,
          "Air module protrudes from Layer envelope");
  return {{"layer", number}, {"envelope_r_min_mm", inner}, {"envelope_r_max_mm", outer},
          {"envelope_half_z_mm", halfZ}, {"module_half_mm", coordinates(moduleHalf)},
          {"module_center_mm", coordinates(inParent(placement, Vector::Zero()))},
          {"module_clearance_to_tube_mm", coordinates(clearance)},
          {"layer_clearance_to_world_mm", coordinates(worldClearance)}};
}

} // namespace

int main(int argc, char** argv) {
  const bool production = argc == 4 && std::string(argv[3]) == "mosaix";
  if ((argc != 3 && argc != 4) || (argc == 4 && !production && std::string(argv[3]) != "6") ||
      std::filesystem::exists(argv[2])) {
    std::cerr << "Usage: MosaixGeometryAudit XML NEW_JSON [6|mosaix]\n";
    return 64;
  }
  const int layerCount = argc == 4 ? 6 : 1;
  Json report = {{"tiles", Json::array()}, {"layers", Json::array()}, {"rays", Json::array()},
                 {"conversion_passed", false}, {"navigation_passed", false}};
  try {
    auto& detector = dd4hep::Detector::getInstance();
    detector.fromXML(argv[1]);
    detector.apply("DD4hepVolumeManager", 0, nullptr);
    dd4hep::rec::CellIDPositionConverter converter(detector);
    const auto readout = detector.readout(production ? "MosaixHits" : "MosaixFixtureHits");
    const auto segmentation = readout.segmentation();
    require(segmentation.type() == "CartesianGridXY", "Expected MOSAIX CartesianGridXY segmentation");
    if (layerCount == 6) report["bit_fields"] = auditBitFields(*readout.idSpec().decoder(), layerCount);
    auto logger = spdlog::stdout_color_mt("mosaix_geometry");
    ActsGeometryProvider provider;
    provider.initialize(&detector, "", logger, logger);
    const auto& ctx = provider.getActsGeometryContext();
    require(provider.trackingGeometry() != nullptr &&
                provider.surfaceMap().size() == std::size_t(tileCount * layerCount),
            "Unexpected number of sensitive ACTS surfaces");
    require(detector.detector(production ? "Mosaix" : "MosaixFixture").children().size() == std::size_t(layerCount),
            "Unexpected number of Layer DetElements");
    const auto* worldBox = dynamic_cast<TGeoBBox*>(gGeoManager->GetTopVolume()->GetShape());
    require(worldBox, "Expected a box world volume");
    const Vector worldHalf = boxHalfSize(*worldBox);
    std::map<std::uint64_t, int> surfaceTiles;
    std::set<std::uint64_t> volumeIds;
    std::set<std::string> paths;
    std::set<const TGeoVolume*> physicalVolumes;
    std::vector<Vector> centers;
    std::vector<Vector> columnAxes;
    double previousOuter = 0.;
    std::size_t samples = 0;
    for (int layerNumber = 0; layerNumber < layerCount; ++layerNumber) {
      for (int tile = 0; tile < tileCount; ++tile) {
        const auto base = encode({layerNumber, tile, 0, 0}, layerCount);
        const auto* volume = converter.findContext(base);
        require(volume && volume->identifier == base, "Missing exact VolumeID");
        const auto sensor = volume->element;
        const auto module = sensor.parent();
        const auto layer = module.parent();
        require(sensor.volume().isSensitive() && module.children().size() == tileCount &&
                    !module.volume().isSensitive() && !layer.volume().isSensitive() &&
                    layer.children().size() == 1 && layer.id() == layerNumber,
                "Unexpected sensitive DetElement hierarchy");
        const auto* box = dynamic_cast<TGeoBBox*>(sensor.volume().solid().ptr());
        const auto* moduleBox = dynamic_cast<TGeoBBox*>(module.volume().solid().ptr());
        const auto* tube = dynamic_cast<TGeoTube*>(layer.volume().solid().ptr());
        require(box && moduleBox && tube && module.volume().ptr()->GetNdaughters() == tileCount &&
                    layer.volume().ptr()->GetNdaughters() == 1,
                "Expected a tube layer, box module and 12 physical tiles");
        require(volumeIds.insert(base).second && paths.insert(sensor.path()).second &&
                    physicalVolumes.insert(sensor.volume().ptr()).second,
                "Duplicate VolumeID, DetElement path or Sensitive Volume");
        const Vector half = boxHalfSize(*box);
        const Vector moduleHalf = boxHalfSize(*moduleBox);
        const Vector clearance = tileClearance(sensor, half, moduleHalf);
        if (tile == 0) {
          report["layers"].push_back(auditLayer(layerNumber, layer, module, *tube, moduleHalf,
                                               worldHalf, previousOuter));
          previousOuter = tube->GetRmax() / dd4hep::mm;
        }
        const auto* surface = provider.surfaceMap().at(base);
        require(surfaceTiles.emplace(surface->geometryId().value(), tile).second,
                "Duplicate ACTS GeometryIdentifier");

        const Vector center = millimeters(volume->localToWorld({0, 0, 0}));
        const Vector col = millimeters(volume->localToWorld({dd4hep::mm, 0, 0})) - center;
        const Vector row = millimeters(volume->localToWorld({0, dd4hep::mm, 0})) - center;
        const Vector normal = millimeters(volume->localToWorld({0, 0, dd4hep::mm})) - center;
        const auto transform = surface->localToGlobalTransform(ctx);
        const double hx = half.x();
        const double hy = half.y();
        require(std::abs(hx - 1.7784) < tolerance && std::abs(hy - 4.6176) < tolerance &&
                    std::abs(half.z() - 0.025) < tolerance,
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
            const auto cell = encode({layerNumber, tile, column, r}, layerCount);
            const auto pixel = segmentation.position(cell);
            require((millimeters(pixel) - Vector((column - 77.5) * .0228, (r - 221.5) * .0208, 0)).norm() <
                        tolerance, "Unexpected segmented pixel center");
            const auto global = volume->localToWorld(pixel);
            const auto actsLocal = surface->globalToLocal(ctx, millimeters(global), normal);
            require(actsLocal.ok() && (actsLocal.value() - millimeters(pixel).head<2>()).norm() < tolerance &&
                        (surface->localToGlobal(ctx, actsLocal.value(), normal) - millimeters(global)).norm() <
                            tolerance,
                    "Pixel center does not round-trip through ACTS loc0 and loc1");
            const auto* pixelVolume = converter.findContext(cell);
            require(pixelVolume && pixelVolume->identifier == base &&
                        provider.surfaceMap().at(pixelVolume->identifier) == surface &&
                        segmentation.cellID(pixel, global, base) == cell &&
                        (millimeters(converter.position(cell)) - millimeters(global)).norm() < tolerance,
                    "CellID, position or Volume Context does not round-trip");
            cells.push_back(cell);
            ++samples;
          }
        }
        report["tiles"].push_back({{"layer", layerNumber}, {"tile", tile},
                                   {"volume_id", base}, {"cell_ids", cells},
                                   {"half_mm", coordinates(half)}, {"module_clearance_mm", coordinates(clearance)},
                                   {"geometry_id", surface->geometryId().value()}, {"path", sensor.path()},
                                   {"center", coordinates(center)}, {"column", coordinates(col)},
                                   {"row", coordinates(row)}, {"normal", coordinates(normal)}});
        centers.push_back(center);
        columnAxes.push_back(col);
      }
    }

    // TGeo reports both sibling overlaps and daughter extrusions.
    gGeoManager->CheckOverlaps(1e-7);
    const auto* overlaps = gGeoManager->GetListOfOverlaps();
    report["overlaps_or_extrusions"] = overlaps ? overlaps->GetEntriesFast() : 0;
    require(!overlaps || overlaps->GetEntriesFast() == 0, "TGeo overlap or extrusion");
    report["representative_pixel_samples"] = samples;
    const auto sensitivePlacements = countSensitivePlacements(gGeoManager->GetTopVolume());
    require(sensitivePlacements == physicalVolumes.size(), "Unexpected sensitive placement in the TGeo world");
    report["sensitive_volumes"] = sensitivePlacements;
    report["unique_volume_ids"] = volumeIds.size();
    report["sensitive_detelements"] = paths.size();
    report["sensitive_surfaces"] = surfaceTiles.size();
    report["conversion_passed"] = true;

    if (layerCount == 6) {
      report["navigation_passed"] = mosaix_navigation::auditMosaixNavigation(provider, report, layerCount);
    } else {
      mosaix_navigation::auditMosaixSeedRange(provider, report, layerCount);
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
    }
  } catch (const std::exception& error) {
    report["error"] = error.what();
    std::cerr << error.what() << '\n';
  }
  std::ofstream output(argv[2]);
  output << report.dump(2) << '\n';
  return output && report["conversion_passed"] == true && report["navigation_passed"] == true ? 0 : 1;
}
