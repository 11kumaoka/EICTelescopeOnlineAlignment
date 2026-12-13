cmake_minimum_required(VERSION 3.20)
project(MosaixDigitization LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)

find_package(EICrecon CONFIG REQUIRED)
find_package(JANA REQUIRED)
find_package(DD4hep REQUIRED COMPONENTS DDCore DDRec)
find_package(EDM4EIC REQUIRED)
find_package(algorithms REQUIRED)
find_path(EICRECON_INCLUDE_DIR extensions/jana/JOmniFactory.h HINTS /opt/local/include/EICrecon REQUIRED)

add_library(MosaixDigitization SHARED MosaixDigitization.cc)
set_target_properties(MosaixDigitization PROPERTIES PREFIX "")
target_include_directories(MosaixDigitization PRIVATE ${EICRECON_INCLUDE_DIR})
target_compile_definitions(MosaixDigitization PRIVATE USE_MODERN_PODIO_GLUE=1)
target_link_libraries(MosaixDigitization PRIVATE EICrecon::algorithms_digi_library
  JANA::jana2_shared_lib DD4hep::DDCore DD4hep::DDRec EDM4EIC::edm4eic algorithms::core)
