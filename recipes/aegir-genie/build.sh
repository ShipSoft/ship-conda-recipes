#!/bin/bash
set -euxo pipefail
# genie-config (invoked by CMakeLists) resolves Make.config through $GENIE.
export GENIE=${GENIE:-$PREFIX/share/genie}
cmake ${CMAKE_ARGS} -G Ninja -S "${SRC_DIR}" -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_SCAN_FOR_MODULES=OFF \
    -DCMAKE_CXX_STANDARD=23 \
    -DCMAKE_INSTALL_LIBDIR=lib
cmake --build build --parallel "${CPU_COUNT}"
cmake --install build
