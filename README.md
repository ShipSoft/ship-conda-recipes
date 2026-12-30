# ship-conda-recipes

Conda recipes for SHiP experiment packages not available on conda-forge.

Built with [rattler-build](https://prefix-dev.github.io/rattler-build/) and hosted
on [prefix.dev/ship-experiment/stable](https://prefix.dev/channels/@ship-experiment/stable).
The old `prefix.dev/ship` channel no longer receives uploads.

The [packaging guide](https://shipsoft.github.io/Documentation/packaging/) in the SHiP software documentation
explains how to [add a recipe](https://shipsoft.github.io/Documentation/packaging/add-a-recipe/),
[bump a version](https://shipsoft.github.io/Documentation/packaging/bump-a-version/) and how the
[CI workflows and secrets](https://shipsoft.github.io/Documentation/packaging/ci-and-secrets/) fit together.

## Packages

| Package | Upstream candidate? |
|---------|---------------------|
| aegir | No (SHiP-specific) |
| aegir-genie | No (SHiP-specific, links GPL GENIE) |
| fairroot | No (carries patch) |
| fairship | No (SHiP-specific) |
| field-service | No (SHiP-specific) |
| ganga | No (HEP-specific, not in conda-forge today) |
| geant3 | Yes |
| genfit | Yes |
| genie | No (GPL, links SHiP-specific drivers) |
| genie-data | No (ships with `genie`) |
| genie-splines-ship | No (SHiP-specific splines) |
| mp-units | Yes (conda-forge feedstock) |
| npdb-client | No (SHiP-specific, split recipe with `python-npdb-client`) |
| photospp | Yes |
| pythia6 | No (ShipSoft fork) |
| random123 | Yes (conda-forge feedstock) |
| rootegpythia6 | No (niche) |
| shannon | No (SHiP-specific) |
| ship-ci-metrics | No (SHiP-specific) |
| ship-field-maps | No (SHiP-specific data) |
| ship-random | No (SHiP-specific) |
| shipdatamodel | No (SHiP-specific) |
| shipgeometry | No (SHiP-specific) |
| shipgeometryservice | No (SHiP-specific) |
| trout | No (SHiP-specific) |

### Dependency graph

Solid arrows point from a package to its host or run requirements; dotted
arrows mark tools only used to build it. Dashed nodes come from conda-forge.
An arrow is left out when another path already implies it: trout links ROOT
directly, for example, but reaches it through shipdatamodel too. genie comes in a pythia6 and a pythia8
build; only the pythia6 one needs rootegpythia6. ganga, ship-ci-metrics and
npdb-client don't depend on anything here and aren't shown.

```mermaid
flowchart TD
    aegir-genie --> aegir
    aegir-genie --> genie
    aegir --> field-service
    aegir --> phlex
    aegir --> ship-random
    aegir --> shipgeometryservice
    trout --> field-service
    trout --> phlex
    trout --> ship-random
    trout --> shipgeometryservice
    shannon --> phlex
    shannon --> ship-random
    shannon --> shipdatamodel
    ship-field-maps -.-> field-service
    field-service --> ACTS
    field-service --> Geant4
    field-service --> shipdatamodel
    shipgeometryservice --> Geant4
    shipgeometryservice --> GeoModel
    shipgeometry --> GeoModel
    shipgeometry --> mp-units
    shipdatamodel --> mp-units
    shipdatamodel --> ROOT
    ship-random --> random123
    phlex --> ROOT
    fairship --> ACTS
    fairship --> fairroot
    fairship --> genfit
    fairship --> genie
    fairship --> rootegpythia6
    fairroot --> geant3
    fairroot --> Geant4
    fairroot --> pythia6
    genie-splines-ship -.-> genie
    genie --> genie-data
    genie -->|pythia6 build| rootegpythia6
    genie --> ROOT
    rootegpythia6 --> pythia6
    rootegpythia6 --> ROOT
    geant3 --> ROOT
    genfit --> ROOT
    photospp --> ROOT

    classDef external fill:#eee,stroke:#888,stroke-dasharray:4 2,color:#333
    class ROOT,Geant4,GeoModel,ACTS external
```

### Upstreamed to conda-forge

Previously packaged here, now consumed directly from conda-forge:

- [FairLogger](https://github.com/conda-forge/fairlogger-feedstock)
- [FairCMakeModules](https://github.com/conda-forge/faircmakemodules-feedstock)
- [cetmodules](https://github.com/conda-forge/cetmodules-feedstock)
- [libjsonnet](https://github.com/conda-forge/libjsonnet-feedstock)
- [vmc](https://github.com/conda-forge/vmc-feedstock)
- [vgm](https://github.com/conda-forge/vgm-feedstock)
- [phlex](https://github.com/conda-forge/phlex-feedstock)
- [GeoModel](https://github.com/conda-forge/geomodel-feedstock)
- [geant4-vmc](https://github.com/conda-forge/geant4-vmc-feedstock)

### Pythia 8 version

Pythia doesn't keep ABI between releases. conda-forge's pythia8 pins its
run_export to the release (`>=8.318,<8.319.0a0`), and every package here that
links pythia8 is built against conda-forge's, so it keeps 8.318 at runtime.
When conda-forge moves to a new release, wait for root-feedstock to rebuild
against it, then bump `build.number` in every recipe with `pythia8` in
`host:`.

From ROOT 6.42.02, `TPythia8.h` only forward-declares `Pythia8::Pythia`, so
code that uses the Pythia object has to include `Pythia8/Pythia.h` itself.
That includes PyROOT: declare the header to cling before calling methods on
the object `TPythia8::Pythia8()` returns.

## Recipe conventions

### Compiler versions (`global-variants.yaml`)

Every build passes `global-variants.yaml` with `--variant-config`: `build.yml`,
`nightly-main.yml` and the pixi build tasks. It pins `c_compiler_version` and
`cxx_compiler_version` to the versions in conda-forge's global pinning. Without
it rattler-build uses the newest compiler on conda-forge, and a package built
with a newer GCC than its consumers can fail to link in their environments
(seen with `std::format` code built by GCC 16 and linked by GCC 15). Move the
pin when conda-forge does, and bump `build.number` in every recipe whose build
string changes, so the rebuilds supersede the old builds.

### Geant4 version (`global-variants.yaml`)

`global-variants.yaml` also pins `geant4`, so every recipe that lists `geant4`
in `host:` is built against the same release, and geant4's `run_exports` pin
the packages to it at runtime. Without the pin each recipe takes whatever its
other dependencies allow. That left fairroot and fairship on 11.4.2 (held back
by geant4-vmc) while aegir, trout and shipgeometryservice moved to 11.4.3, and
the two halves could not be installed together. Moving the pin is a physics
change, so do it on purpose: first check that conda-forge has geant4-vmc, vgm
and geomodel builds for the new version, then bump `build.number` in every
recipe that lists `geant4` in `host:`.

The nightly builds don't follow on their own: `nightly-main.yml` skips a
library commit that is already on the nightly channel, and moving the pin
changes no library commit. Once the stable packages are published, run
`nightly-main.yml` by hand with `force` for each nightly library that lists
`geant4` (shipgeometryservice and field-service), and check that the
consumers' main-deps jobs solve with the new builds.

### Platforms

Everything is built for linux-64. The Amaru stack is also built for
linux-aarch64: aegir, aegir-genie, shannon, trout, shipdatamodel,
shipgeometry, shipgeometryservice, field-service, mp-units, and the GENIE
chain (genie, pythia6, rootegpythia6). osx-arm64 gets shipdatamodel,
field-service, shipgeometry, shipgeometryservice, mp-units, ship-random and
the GENIE chain. aegir, aegir-genie, shannon and trout skip osx because they
need phlex 0.4, which conda-forge doesn't build for osx-arm64 against ROOT
6.42; macOS support for these comes with the move to phlex 0.5.
`build.yml` runs one native job
per platform (`platforms` in the shared rattler-build workflow),
`nightly-main.yml` does the same for each library, and the aegir dev builds
run on the Linux runners.

The FairShip stack (fairship, fairroot, geant3, genfit, photospp)
and npdb-client stay linux-64 only. Their recipes skip every other platform
with `target_platform != "linux-64"`, so a `--recipe-dir` build on an arm64
runner leaves them out. noarch recipes need no skip. Each CI job builds the
noarch packages it needs, and only the linux-64 job uploads them.

Recipes request the sysroot as `if: linux` / `then: sysroot_${{ target_platform
}} 2.17.*` instead of `${{ stdlib('c') }}`. `stdlib('c')` would add
`c_stdlib` and `c_stdlib_version` to the hash of every compiled package and
force a rebuild of the whole channel on linux-64. On macOS the same entry
falls through to `else: ${{ stdlib('c') }}`, which only renders there.

macOS needs two settings, both in `global-variants.yaml` behind `if: osx`:

- clang 20 instead of conda-forge's default 21. conda-forge's `root_base` on
  macOS requires `libcxx-devel 20.*`, the headers of the clang cling was built
  with, so any environment that has ROOT and a compiler gets clang 20.
  root-feedstock and phlex-feedstock build with it for the same reason.
- deployment target 13.3 (`c_stdlib_version`). `std::format` of floating-point
  values needs `std::to_chars`, which libc++ only provides from macOS 13.3.

Library tests use `rattler-build`'s `package_contents:` (`lib:`) for ordinary
shared libraries, which resolves `.dylib` on macOS and `.so` on Linux
automatically (accepting versioned or unprefixed names as well). CMake `MODULE`
libraries, such as the phlex plugins, keep the `.so` suffix on macOS too, so
they are listed under `files:` (`lib/lib*.so`).

### Build conventions and linking checks

- **Ninja generator**: CMake recipes build with `-G Ninja` and depend on
  `ninja` instead of `make` (only non-CMake builds like `genie` and `photospp`,
  plus the temporary `recipes/phlex` conda-forge override, keep `make`).
  They also pass `-DCMAKE_CXX_SCAN_FOR_MODULES=OFF`. With Ninja, CMake scans
  C++20 and later sources for modules by default, and on macOS that needs
  `clang-scan-deps`, which the build environment doesn't have. None of the
  packages use modules.
- **Overlinking (`build.dynamic_linking.overlinking_behavior: error`)**:
  enabled on standalone library recipes (`pythia6`, `rootegpythia6`, `genfit`,
  `geant3`, `shipdatamodel`, `shipgeometry`, `shannon`, `npdb-client` —
  inherited by `python-npdb-client` — and `photospp`). It is intentionally
  omitted on:
  - `field-service` and `shipgeometryservice`, where `rattler-build` 0.81 has a
    false positive on staging-inherited outputs (flagging `libc.so.6` and
    sibling subpackages);
  - Geant4/GENIE framework consumers (`aegir`, `aegir-genie`, `trout`,
    `fairroot`, `fairship`, `genie`), where `rattler-build` checks `DT_NEEDED`
    only against direct `run:` dependencies and flags transitive framework DSOs
    (`libfreetype`, `libxerces-c`, `libEGPythia6`). `fairship` checks its full
    runtime closure with `ldd` in the test environment instead.
- **Overlapping files**: `pixi run build-all` passes
  `--error-overlapping-files` to catch duplicate files across outputs of
  multi-output recipes locally (CI invokes the shared
  `ShipSoft/.github` workflow, which does not pass extra build flags yet).

### ROOT C++ standard variants (`root_cxx_standard` / `root_base`)

conda-forge splits ROOT builds by C++ standard: consumers put `root_base` and
the `root_cxx_standard` marker in `host:` and rely on `root_base`'s
`run_exports`. Everything here builds against the cxx23 ROOT. Most
ROOT-linking recipes set that through two keys in their `variants.yaml`:

- `root_cxx_standard` (`"23"`) is a variant key: it is folded into the
  package hash, constrains the `root_base` build selected in `host:`, and,
  where the package compiles with an explicit standard, is read by
  `build.sh` as `$root_cxx_standard`. We no longer build cxx20 variants.
  FairShip itself still supports C++20 (it compiles with whatever standard
  its ROOT was built with), for the shipdist/CVMFS releases.
- `root_base` must be pinned explicitly as well. A bare
  `root_base` host spec resolves, under `root_cxx_standard` 23, to the legacy
  pre-cxx-split `root_base` 6.36.06 — that build declares no
  `root_cxx_standard` dependency, so it spuriously satisfies the C++23 marker
  and the solver prefers it. Pinning keeps every recipe on the same ROOT
  series, as conda-forge's global `root_base` pin does. Everything is on
  `6.42.02`, which conda-forge builds for C++23 only. `recipes-dev/phlex` is
  not part of the lockstep: it keeps its own series pin (`6.42`), matched to
  the Amaru stack's lock files.

Because `root_base` is pinned by us rather than tracked to conda-forge, a
rebuild reproduces the same pin — so the channel-drift check reports it apart
from genuine stale pins and the `recipes` leg never bumps `build.number` for
it. When conda-forge's pinning moves past the pin, the `variants` leg opens a
separate `variant-drift` PR advancing it across every `variants.yaml` under
`recipes/` at once, together with a `build.number` bump so the rebuilt
packages supersede the old-variant builds instead of tying with them.
That PR is a real ROOT upgrade rather than a routine refresh, so review it on
its own merits. Every published
ROOT-linking recipe carries the pin, rootegpythia6 included: fairship and genie list
rootegpythia6 in `host:` and pin `root_base` themselves, so a rootegpythia6
left to float to conda-forge's current ROOT either makes their host env
unsolvable or sends the solver back to a pre-`root_base` build from the
channel. `ci/check-variant-lockstep.py` enforces that at review time: every
`root_base` value a recipe pins must be among the values of each ROOT-linking
recipe in its `host:`. It runs as a prek hook and needs no network access.
If recipes ever list two `root_base` values again, the channel-drift check
treats it as a build matrix and opens no `variant-drift` PR for it.

For packages whose upstream build system sets no explicit C++ standard
(photospp's autotools, GENIE's perl configure — both inherit ROOT's standard
via `root-config`), there is no compile flag to drive; the variant only makes
the ROOT build they link against deterministic.

The C++23-only aegir stack (aegir, aegir-genie, field-service, shannon,
trout) builds a single variant and constrains ROOT in `host:` instead —
`root_base` plus `root_cxx_standard ==23` — which equally excludes the
legacy 6.36.06 build. All of them require `>=6.42`.

### Known upstream workarounds

Workarounds carried by several recipes at once are documented here; the
recipes carry a one-line pointer. Single-recipe workarounds keep their full
rationale inline next to the pin. Each entry states the condition under which
it can be dropped.

- **`eigen-abi-devel` in `host:`** (aegir, aegir-genie, shipgeometry,
  shipgeometryservice, trout): `GeoModelCoreConfig.cmake` does
  `find_dependency(Eigen3)`; per the conda-forge eigen-feedstock README
  (case B), consumers of a library that exposes Eigen in public headers must
  list `eigen-abi-devel` in host.
  *Remove when* conda-forge geomodel-feedstock ships `-devel` outputs
  (case C).
- **`eigen-abi` excluded from the channel-drift check**
  (`ci/check-channel-drift.py` `IGNORE_DEPS`): every geomodel-core consumer
  inherits an exact `eigen-abi` pin from geomodel-core's baked `eigen`
  run_export. conda-forge geomodel-core is still on `eigen-abi 5.0.1.80` while
  conda-forge ships `5.0.1.100`, so the marker reads as "behind" — but it's an
  ABI lock a SHiP rebuild can't advance, so the drift check skips it.
  *Remove when* conda-forge geomodel-core is rebuilt against the newer
  eigen-abi.
- **`libboost-devel` pinned globally (`global-variants.yaml`)**: fairship links
  both fairroot and acts-core, and the Amaru stack links both phlex and
  acts-core, so all of them have to use the same Boost ABI. conda-forge's
  acts-core follows conda-forge's libboost migration (`1.90`), while newer
  unmigrated Boost releases (`1.93`) already appear on conda-forge. The global
  pin keeps every Boost-linking recipe on the migration. Advance it when
  conda-forge's libboost migration moves.
- **`nlohmann_json` in `host:`** (trout): trout 0.4.0 still uses
  shipgeometry 0.3, whose `SHiPGeometryConfig.cmake` calls
  `find_dependency(GeoModelTools)`, and `GeoModelToolsConfig.cmake` in turn
  calls `find_dependency(nlohmann_json 3.12.0)`. geomodel-tools has listed
  nlohmann_json in `run:` since 6.33.0 build 1, so trout no longer needs it
  either; it stays only to avoid a rebuild for this change alone.
  *Remove when* trout moves to geometry service 0.7.
- **`libnsl` as an explicit dependency** (genie, aegir-genie): conda-forge
  log4cpp 1.1.4 underdeclares its libnsl runtime dependency
  (`liblog4cpp.so.5` has `DT_NEEDED libnsl.so.3` but the package only depends
  on libgcc/libstdcxx).
  *Remove when* the conda-forge log4cpp feedstock declares it.

## Building

```bash
pixi install
pixi run build-all
```

Builds every recipe under `recipes/`. rattler-build resolves the
cross-recipe dependency order from each recipe's `requirements:` block
and skips packages that have already been built.

To build a single recipe:

```bash
pixi run rattler-build build --recipe recipes/<package-name> \
    --variant-config global-variants.yaml \
    --channel https://prefix.dev/ship-experiment/stable --channel conda-forge
```

## Nightly main builds

`.github/workflows/nightly-main.yml` builds the `main` branch of the
ShipSoft libraries used by aegir, Shannon and Trout (ship-random,
shipdatamodel, shipgeometry, shipgeometryservice, field-service) every night
and uploads them to [prefix.dev/ship-experiment/nightly](https://prefix.dev/channels/@ship-experiment/nightly).
Consumer repos run advisory PR jobs against these builds, so a PR can use an
unreleased library change before it is released.

`scripts/mainify-recipe.py` derives each build from the release recipe here:
the source becomes the main commit, the build number is the commit count on
main, and the build string is `main_<sha7>_<hash>`. The version stays at the
last release. Each library builds against released dependencies only, never
against other nightly packages, and the recipe tests are skipped because
they check the release's file list. A commit already on the channel is not
rebuilt; dispatch the workflow with `force` to rebuild it.

To build one library's main locally:

```bash
pixi run -e nightly mainify-recipe \
    recipes/ship-random ship-random <sha> <commit-count> /tmp/ship-random-main
pixi run rattler-build build --recipe /tmp/ship-random-main \
    --variant-config global-variants.yaml \
    --channel https://prefix.dev/ship-experiment/stable --channel conda-forge
```

## Dev builds of upstream PRs

`recipes-dev/` holds recipes that are never published. `build-all` only
builds `recipes/`. `recipes-dev/phlex` mirrors the conda-forge phlex-feedstock
recipe but builds from a git ref. It writes into a local channel at
`../ship-local-channel`, which downstream dev environments resolve ahead of
conda-forge:

```bash
pixi run build-phlex-pr <pr-number|branch|tag|sha>
```
