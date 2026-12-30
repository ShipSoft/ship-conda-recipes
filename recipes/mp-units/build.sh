#!/bin/bash
set -euxo pipefail
cmake ${CMAKE_ARGS} -G Ninja -S ${SRC_DIR}/src -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_SCAN_FOR_MODULES=OFF \
    -DCMAKE_CXX_STANDARD=20 \
    -DCMAKE_INSTALL_LIBDIR=lib \
    -DMP_UNITS_API_CONTRACTS=MS-GSL \
    -DMP_UNITS_BUILD_CXX_MODULES=OFF
cmake --build build --parallel ${CPU_COUNT}
cmake --install build
