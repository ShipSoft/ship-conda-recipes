#!/bin/bash
set -euxo pipefail
cmake ${CMAKE_ARGS} -G Ninja -S ${SRC_DIR} -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_SCAN_FOR_MODULES=OFF \
    -DCMAKE_CXX_STANDARD=23 \
    -DCMAKE_INSTALL_LIBDIR=lib \
    -DBUILD_SHARED_LIBS=ON \
    -DBUILD_TESTING=OFF
cmake --build build --parallel ${CPU_COUNT}
cmake --install build
