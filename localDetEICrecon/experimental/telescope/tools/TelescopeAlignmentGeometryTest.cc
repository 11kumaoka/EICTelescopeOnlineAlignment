#include "../alignment/AlignedDD4hepDetectorElement.h"

#include <Acts/Geometry/TrackingGeometry.hpp>
#include <Acts/Surfaces/Surface.hpp>
#include <ActsPlugins/DD4hep/ConvertDD4hepDetector.hpp>
#include <DD4hep/Detector.h>

#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string>
#include <unistd.h>

int main(int argc, char** argv) {
  if (argc != 3) {
    std::cerr << "Usage: TelescopeAlignmentGeometryTest SVT_XML SENSOR_VOLUME_ID\n";
    return 64;
  }

  using namespace telescope;
  const auto volume = std::stoull(argv[2]);
  auto& detector = dd4hep::Detector::getInstance();
  detector.fromXML(argv[1]);
  detector.apply("DD4hepVolumeManager", 0, nullptr);
  const auto logger = Acts::getDefaultLogger("alignment-geometry-test", Acts::Logging::WARNING);
  const auto nominalContext = Acts::GeometryContext::dangerouslyDefaultConstruct();
  auto geometry = ActsPlugins::convertDD4hepDetector(
      detector.world(), *logger, Acts::equidistant, Acts::equidistant, Acts::equidistant,
      Acts::UnitConstants::mm, Acts::UnitConstants::mm, Acts::UnitConstants::fm,
      ActsPlugins::sortDetElementsByID, nominalContext, nullptr,
      std::make_shared<Acts::GeometryIdentifierHook>(),
      [](const dd4hep::DetElement& element, ActsPlugins::TGeoAxes axes, double scale,
         std::shared_ptr<const Acts::ISurfaceMaterial> material) {
        return std::make_shared<AlignedDD4hepDetectorElement>(
            element, axes, scale, std::move(material));
      });

  const Acts::Surface* sensor = nullptr;
  const AlignedDD4hepDetectorElement* placement = nullptr;
  geometry->visitSurfaces([&](const Acts::Surface* surface) {
    const auto* element =
        dynamic_cast<const AlignedDD4hepDetectorElement*>(surface->surfacePlacement());
    if (element && element->identifier() == volume && !sensor) {
      sensor = surface;
      placement = element;
    }
  });
  if (!sensor) {
    throw std::runtime_error("No SVT sensitive surface from the DD4hep element factory");
  }
  const Acts::Vector3 nominalCenter = sensor->center(nominalContext);
  auto moved = placement->nominalTransform();
  const Acts::Vector3 shift{0., 0.15, 0.};
  moved.translation() += shift;
  GeometryAlignmentService alignment({});
  const auto contextA = alignmentContext(alignment.accept(0));
  SensorTransforms transforms{{placement->identifier(), moved}};
  if (!alignment.schedule(0, 1, 1, std::move(transforms))) {
    throw std::runtime_error("Known-alignment test transition rejected");
  }
  const auto contextB = alignmentContext(alignment.accept(1));
  if (!sensor->center(contextB).isApprox(nominalCenter + shift, 1e-12) ||
      !sensor->center(contextA).isApprox(nominalCenter, 1e-12) ||
      !sensor->center(nominalContext).isApprox(nominalCenter, 1e-12)) {
    throw std::runtime_error("ACTS surface transform does not match its context");
  }
  std::cout << std::setprecision(17) << "pid=" << getpid() << " surface=" << sensor->geometryId().value()
            << " volume=" << placement->identifier()
            << " sequence=0 version=0 center=" << sensor->center(contextA).transpose()
            << " sequence=1 version=1 center=" << sensor->center(contextB).transpose() << '\n';
}
