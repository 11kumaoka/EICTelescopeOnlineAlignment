cmake_minimum_required(VERSION 3.16)
project(MosaixGeometryFixture LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
find_package(Acts REQUIRED COMPONENTS PluginDD4hep)
find_package(DD4hep REQUIRED COMPONENTS DDCore DDRec)
find_package(EICrecon CONFIG REQUIRED)
find_package(nlohmann_json REQUIRED)
find_package(spdlog REQUIRED)
add_subdirectory(../telescope_geometry baseline)
add_executable(MosaixGeometryAudit audit.cc)
add_dependencies(MosaixGeometryAudit Components_TestbenchBarrelMetadata)
target_link_libraries(MosaixGeometryAudit PRIVATE EICrecon::algorithms_tracking_library
  Acts::Core Acts::PluginDD4hep DD4hep::DDCore DD4hep::DDRec
  nlohmann_json::nlohmann_json spdlog::spdlog)
