#!/usr/bin/env bash
set -euxo pipefail

export CARGO_NET_RETRY=10
export CARGO_HTTP_TIMEOUT=120

cd "${SRC_DIR}/npdb-client"

cargo-bundle-licenses --format yaml --output "${SRC_DIR}/THIRDPARTY.yml"

cmake ${CMAKE_ARGS} -G Ninja -S . -B build \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_CXX_SCAN_FOR_MODULES=OFF \
    -DCMAKE_INSTALL_PREFIX="${PREFIX}" \
    -DCMAKE_INSTALL_LIBDIR=lib

cmake --build build --parallel "${CPU_COUNT}"
cmake --install build
