// Straight rays audited through a single official ACTS Navigator state each.
#pragma once

#include <Acts/Geometry/CylinderVolumeBounds.hpp>
#include <Acts/Geometry/Layer.hpp>
#include <Acts/Geometry/TrackingGeometry.hpp>
#include <Acts/Geometry/TrackingVolume.hpp>
#include <Acts/Geometry/VolumeBounds.hpp>
#include <Acts/Propagator/Navigator.hpp>
#include <Acts/Surfaces/SurfaceArray.hpp>
#include <Acts/Utilities/IAxis.hpp>
#include <algorithms/tracking/ActsGeometryProvider.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

namespace mosaix_navigation {

using Json = nlohmann::json;
using Vector = Acts::Vector3;
using Address = std::array<int, 2>;

inline Json coordinates(const Vector& point) {
  return {point.x(), point.y(), point.z()};
}

inline Vector readVector(const Json& vector) {
  return Vector(vector.at(0).get<double>(), vector.at(1).get<double>(), vector.at(2).get<double>());
}

inline Acts::Navigator::Config navigatorConfig(const ActsGeometryProvider& provider) {
  Acts::Navigator::Config config;
  config.trackingGeometry = provider.trackingGeometry();
  config.resolveSensitive = true;
  config.resolveMaterial = false;
  config.resolvePassive = false;
  return config;
}

inline Json trackingVolumeInfo(const Acts::TrackingVolume* volume) {
  if (!volume) return nullptr;
  const auto& bounds = volume->volumeBounds();
  Json report = {{"name", volume->volumeName()}, {"geometry_id", volume->geometryId().value()},
                 {"bounds_type", static_cast<int>(bounds.type())}, {"bounds_values", bounds.values()}};
  if (const auto* cylinder = dynamic_cast<const Acts::CylinderVolumeBounds*>(&bounds)) {
    using Bounds = Acts::CylinderVolumeBounds;
    report["cylinder_bounds_mm"] = {{"r_min", cylinder->get(Bounds::eMinR)},
                                    {"r_max", cylinder->get(Bounds::eMaxR)},
                                    {"half_z", cylinder->get(Bounds::eHalfLengthZ)}};
  }
  return report;
}

inline Json seedVolume(const ActsGeometryProvider& provider, const Vector& origin) {
  const auto* volume =
      provider.trackingGeometry()->lowestTrackingVolume(provider.getActsGeometryContext(), origin);
  return trackingVolumeInfo(volume);
}

// Probe both starts from Phase 1 against the same tile and actual TrackingGeometry.
inline void auditMosaixSeedRange(const ActsGeometryProvider& provider, Json& report, int layers) {
  const auto* world = provider.trackingGeometry()->highestTrackingVolume();
  report["tracking_world"] = trackingVolumeInfo(world);
  report["tracking_volumes"] = Json::array();
  world->visitVolumes([&](const Acts::TrackingVolume* volume) {
    report["tracking_volumes"].push_back(trackingVolumeInfo(volume));
  });

  const Vector first = readVector(report.at("tiles").at(0).at("center"));
  const Vector direction = Vector::UnitX();
  const auto& context = provider.getActsGeometryContext();
  Acts::Navigator navigator(navigatorConfig(provider));
  report["seed_probes"] = Json::array();
  for (double upstream : {10., 1.}) {
    const Vector origin = first - upstream * direction;
    const auto volume = seedVolume(provider, origin);
    auto state = navigator.makeState(Acts::Navigator::Options(context));
    const auto initialized = navigator.initialize(state, origin, direction, Acts::Direction::Forward());
    Json test = {{"position_mm", coordinates(origin)}, {"direction", coordinates(direction)},
                 {"upstream_from_tile_center_mm", upstream}, {"cylindrical_radius_mm", origin.head<2>().norm()},
                 {"lowest_tracking_volume", volume}, {"initialization_passed", initialized.ok()}};
    if (!initialized.ok()) test["initialization_error"] = initialized.error().message();
    report["seed_probes"].push_back(test);
  }

  if (layers == 1) {
    const auto& probes = report.at("seed_probes");
    report["phase1_seed_boundary_observed"] =
        probes.at(0).at("lowest_tracking_volume").is_null() &&
        probes.at(0).at("initialization_passed") == false &&
        !probes.at(1).at("lowest_tracking_volume").is_null() &&
        probes.at(1).at("initialization_passed") == true;
  }
}

struct Tile {
  Address address;
  std::uint64_t geometryId;
  Vector center;
  Vector column;
  Vector row;
  Vector normal;
  Vector half;
};

struct Hit {
  Address address;
  std::uint64_t geometryId;
  double path;
  double column;
  double row;
};

// Compute the bounded intersections independently of ACTS navigation. The
// rectangle frames and dimensions come from the audited DD4hep placements.
inline std::vector<Hit> intersectTiles(const std::vector<Tile>& tiles, const Vector& origin,
                                       const Vector& direction) {
  std::vector<Hit> hits;
  for (const auto& tile : tiles) {
    const double cosNormal = tile.normal.dot(direction);
    if (std::abs(cosNormal) < 1e-12) continue;
    const double path = tile.normal.dot(tile.center - origin) / cosNormal;
    if (path <= 0.) continue;
    const Vector relative = origin + path * direction - tile.center;
    const double column = relative.dot(tile.column);
    const double row = relative.dot(tile.row);
    if (std::abs(column) <= tile.half.x() && std::abs(row) <= tile.half.y()) {
      hits.push_back({tile.address, tile.geometryId, path, column, row});
    }
  }
  std::ranges::sort(hits, {}, &Hit::path);
  return hits;
}

inline Json navigate(const ActsGeometryProvider& provider, const Vector& origin, const Vector& direction,
                     const std::map<std::uint64_t, Address>& addresses, const std::vector<Hit>& expectedHits) {
  Json report = {{"seed_mm", coordinates(origin)}, {"direction", coordinates(direction)},
                 {"seed_tracking_volume", seedVolume(provider, origin)},
                 {"expected", Json::array()}, {"hits", Json::array()}, {"steps", Json::array()},
                 {"passed", false}};
  std::vector<Address> expected;
  for (const auto& hit : expectedHits) {
    expected.push_back(hit.address);
    report["expected"].push_back({{"address", hit.address}, {"geometry_id", hit.geometryId},
                                  {"path_mm", hit.path}, {"local_mm", {hit.column, hit.row}}});
  }
  const auto& context = provider.getActsGeometryContext();
  Acts::Navigator navigator(navigatorConfig(provider));
  Acts::Navigator::Options options(context);
  auto state = navigator.makeState(options);
  const auto initialized = navigator.initialize(state, origin, direction, Acts::Direction::Forward());
  report["initialization_passed"] = initialized.ok();
  if (!initialized.ok()) {
    report["termination"] = "initialization_failed";
    report["initialization_error"] = initialized.error().message();
    return report;
  }

  std::vector<Address> hits;
  std::vector<double> hitPaths;
  Vector position = origin;
  std::string termination = "step_limit";
  for (unsigned step = 0; step < 1000; ++step) {
    const auto target = navigator.nextTarget(state, position, direction);
    if (target.isNone()) {
      termination = navigator.endOfWorldReached(state) ? "end_of_world" : "no_target_before_world_exit";
      break;
    }
    const auto& intersection = target.intersection();
    if (!intersection.position().allFinite() || !std::isfinite(intersection.pathLength()) ||
        intersection.pathLength() < -options.surfaceTolerance) {
      termination = "invalid_forward_target";
      break;
    }
    position = intersection.position();
    const auto& surface = target.surface();
    const auto id = surface.geometryId().value();
    const auto tile = addresses.find(id);
    if (tile != addresses.end()) {
      hits.push_back(tile->second);
      hitPaths.push_back(direction.dot(position - origin));
      report["hits"].push_back({{"address", tile->second}, {"geometry_id", id},
                                {"path_mm", hitPaths.back()}, {"position_mm", coordinates(position)}});
    }
    Json targetStep = {{"geometry_id", id}, {"position_mm", coordinates(position)}};
    const auto* layer = surface.associatedLayer();
    if (surface.geometryId().approach() != 0 && layer && layer->surfaceArray()) {
      const auto& array = *layer->surfaceArray();
      targetStep["surface_array_neighbors"] = Json::array();
      for (const auto* candidate : array.neighbors(position, direction)) {
        const auto candidateId = candidate->geometryId().value();
        const auto mapped = addresses.find(candidateId);
        if (mapped != addresses.end()) targetStep["surface_array_neighbors"].push_back(mapped->second);
      }
      targetStep["surface_array_bin_edges"] = Json::array();
      for (const auto* axis : array.getAxes()) {
        targetStep["surface_array_bin_edges"].push_back(axis->getBinEdges());
      }
    }
    report["steps"].push_back(std::move(targetStep));
    navigator.handleSurfaceReached(state, position, direction, surface);
  }
  report["termination"] = termination;
  report["end_position_mm"] = coordinates(position);
  report["missing_expected"] = Json::array();
  for (const auto& expectedHit : expectedHits) {
    if (std::ranges::find(hits, expectedHit.address) != hits.end()) continue;
    const auto& surfaces = provider.surfaceMap();
    const auto found = std::ranges::find_if(surfaces, [&](const auto& entry) {
      return entry.second->geometryId().value() == expectedHit.geometryId;
    });
    Json missing = {{"address", expectedHit.address}, {"geometry_id", expectedHit.geometryId}};
    if (found != surfaces.end()) {
      const auto direct = found->second
                              ->intersect(context, origin, direction, Acts::BoundaryTolerance::None())
                              .closestForward();
      missing["acts_bounded_intersection_valid"] = direct.isValid();
      if (direct.isValid()) missing["acts_bounded_path_mm"] = direct.pathLength();
    }
    report["missing_expected"].push_back(std::move(missing));
  }
  const bool pathsAgree = std::ranges::equal(
      hitPaths, expectedHits, [](double distance, const Hit& hit) { return std::abs(distance - hit.path) < 1e-7; });
  report["passed"] = termination == "end_of_world" && !report["seed_tracking_volume"].is_null() &&
                     hits == expected && pathsAgree;
  return report;
}

inline bool auditMosaixNavigation(const ActsGeometryProvider& provider, Json& report, int layers) {
  auditMosaixSeedRange(provider, report, layers);
  std::vector<Tile> tiles;
  std::map<std::uint64_t, Address> addresses;
  for (const auto& row : report.at("tiles")) {
    Tile tile{{row.at("layer").get<int>(), row.at("tile").get<int>()}, row.at("geometry_id").get<std::uint64_t>(),
              readVector(row.at("center")), readVector(row.at("column")), readVector(row.at("row")),
              readVector(row.at("normal")), readVector(row.at("half_mm"))};
    addresses.emplace(tile.geometryId, tile.address);
    tiles.push_back(tile);
  }

  const auto& first = tiles.at(2);
  const auto& last = tiles.at(12 * (layers - 1) + 5);
  const auto& gapA = tiles.at(2 * 12 + 2);
  const auto& gapB = tiles.at(2 * 12 + 3);
  const double seedX = report.at("layers").at(0).at("module_center_mm").at(0).get<double>() - 1.;
  const Vector axis = Vector::UnitX();

  struct Ray {
    const char* name;
    Vector point;
    Vector direction;
  };
  const std::vector<Ray> rays = {
      {"all_layers", first.center, axis},
      {"other_row_of_tiles", tiles.at(8).center, axis},
      {"different_tiles_per_layer", tiles.at(0).center, (last.center - tiles.at(0).center).normalized()},
      {"inclined", first.center, Vector(1., 0.003, -0.006).normalized()},
      {"column_edge_inside", first.center + (first.half.x() - 0.001) * first.column, axis},
      {"row_edge_inside", first.center + (first.half.y() - 0.001) * first.row, axis},
      {"some_layers_in_gap", first.center, ((gapA.center + gapB.center) / 2. - first.center).normalized()}};
  bool passed = true;
  report["rays"] = Json::array();
  report["ray_method"] = "one installed Acts::Navigator state per straight ray, compared against bounded DD4hep tile intersections";
  report["seed_rule"] = "first module pivot Global X minus 1 mm, require an actual lowest TrackingVolume";
  for (const auto& ray : rays) {
    const Vector origin = ray.point + (seedX - ray.point.x()) / ray.direction.x() * ray.direction;
    const auto expected = intersectTiles(tiles, origin, ray.direction);
    Json result = navigate(provider, origin, ray.direction, addresses, expected);
    std::vector<int> crossedLayers;
    for (const auto& hit : expected) crossedLayers.push_back(hit.address[0]);
    const bool onePerCrossedLayer = std::ranges::adjacent_find(crossedLayers) == crossedLayers.end();
    const std::string name = ray.name;
    bool coverage = onePerCrossedLayer && !expected.empty() && expected.front().address[0] == 0;
    if (name == "all_layers" || name == "other_row_of_tiles" || name == "inclined" ||
        name == "different_tiles_per_layer") {
      coverage &= expected.size() == static_cast<std::size_t>(layers);
    }
    if (name == "different_tiles_per_layer" && !expected.empty()) {
      coverage &= expected.front().address[1] != expected.back().address[1];
    }
    if (name == "some_layers_in_gap" && !expected.empty()) {
      coverage &= expected.size() < static_cast<std::size_t>(layers) && expected.back().address[0] == layers - 1;
    }
    result["case_coverage_passed"] = coverage;
    result["name"] = name;
    result["passed"] = coverage && result.at("passed").get<bool>();
    passed &= result.at("passed").get<bool>();
    report["rays"].push_back(std::move(result));
  }
  return passed;
}

}  // namespace mosaix_navigation
