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
| phlex | Temporary (conda-forge has no ROOT 6.42, see below) |
| pythia6 | No (ShipSoft fork) |
| random123 | Yes (conda-forge feedstock) |
| root | Temporary (conda-forge has no ROOT 6.42, see below) |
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
arrows mark tools only used to build it. Dashed nodes come from conda-forge
(ROOT is currently overridden here, see [Temporary
overrides](#temporary-overrides-of-conda-forge)). An arrow is left out when
another path already implies it: trout links ROOT directly, for example, but
reaches it through shipdatamodel too. genie comes in a pythia6 and a pythia8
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
    shipgeometryservice --> shipgeometry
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

### Temporary overrides of conda-forge

conda-forge ships these, but too old for SHiP. The recipes are copies of the
conda-forge feedstocks with as few changes as possible, and they go away once
conda-forge catches up.

- **phlex 0.4.3** (`recipes/phlex`, linux-64 and linux-aarch64): the
  feedstock's recipe at `b62502c`, with `stdlib('c')` replaced by the sysroot
  convention below and a one-line patch for ROOT 6.42's deprecated
  `RVersion.h` (fatal under phlex's `-Werror`), built against our ROOT 6.42.00 (cxx23, Python 3.14) so
  the Amaru stack can move to 6.42. conda-forge can't build that until it has
  ROOT 6.42. `variants.yaml` pins spdlog, fmt and libboost-devel to the Amaru
  lock files' versions, because the free solve picks incompatible ones without
  conda-forge's global pinning. Only the latest phlex is built: with strict
  channel priority this hides conda-forge's phlex on both platforms, so an
  environment still on ROOT 6.40 can no longer solve a phlex. Drop it once
  conda-forge has phlex built against ROOT 6.42.
- **root 6.42.00** (`recipes-manual/root`, linux-64 and linux-aarch64; 6.40.04
  also on the channel): root-feedstock's recipe at `fedfe95`, moved to 6.42.00
  ahead of conda-forge and built against conda-forge's pythia8 8.318. The
  `EGPythia8` C++ module embeds the Pythia 8 headers ROOT was built with, so
  each build only works with that pythia8 release. Against 8.318, an 8.312
  build's `libEGPythia8` fails to load (missing
  `Pythia8::HadronLevel::moreDecays`), and cling, which takes the Pythia8
  declarations from the module, makes PyROOT read Pythia8 members at the old
  offsets: `particleData.m0(211)` returns 0.0. `variants/` holds the
  feedstock's `.ci_support` files with `pythia8` set to 8.318 (and the smithy-only
  `channel_sources`/`channel_targets` dropped, which clash with `--channel`); the recipe
  adds `test_egpythia8.py`, which checks that cling's Pythia8 view matches
  the library. The build is too big for GitHub runners. Run `pixi run
  build-root` on a large linux-64 build machine and upload `output/` by hand.
  linux-aarch64 is cross-compiled there, through the feedstock's own
  cross-compilation path (the one conda-forge uses for ppc64le). Its tests
  need qemu-user registered with binfmt_misc and `QEMU_LD_PREFIX` set to an
  aarch64 glibc sysroot (from `sysroot_linux-aarch64`). Without them, set
  `NO_TEST=1`. The recipe isn't under `recipes/`, so `build-all` and CI skip
  it.

  6.42 moves cling to LLVM 22. The build takes conda-forge's `clangdev`
  22.1.8 `root_64200` builds, which carry ROOT's patches
  ([clangdev-feedstock#517](https://github.com/conda-forge/clangdev-feedstock/pull/517)).
  Only the build needs clangdev: `root_base` links clang statically and
  depends on conda-forge's unpatched `libllvm22` at runtime.

  Of the feedstock's patches, 0005, 0006, 0014, 0015 and 0017 are upstream in
  6.42 and have been dropped; 0003, 0004, 0007 and 0011 have been rebased.
  `build_root.sh` gains three 6.42 changes. civetweb, JSROOT and MathJax are
  no longer bundled, so it enables their builtins (civetweb isn't on
  conda-forge, and without JSROOT the web GUI loads it from root.cern at
  runtime). When cross-compiling, it first builds a native `cppinterop-tblgen`
  and passes it as `CPPINTEROP_TABLEGEN_EXE`, because CppInterOp otherwise
  calls the tool by bare name in builds that count as cross-compiling. Both
  versions also set `check_connection=OFF`: the configure-time probe fetches a
  file from root.cern that now answers 403, while the downloads themselves come
  from lcgpackages.

  Strict channel priority hides all of conda-forge's builds of `root_base`
  and `root` on every platform where we upload one, so a missing variant
  makes a solve fail instead of falling back. `variants/` holds only the
  variants SHiP uses: Python 3.13 with both C++ standards (FairShip) and
  Python 3.14 with C++23 (the aegir stack) on linux-64, and Python 3.14 with
  both C++ standards on linux-aarch64 (the aegir stack, plus genie and
  rootegpythia6, which CI builds in both standards). Add a variant file
  before a consumer moves to another Python. The 6.40.04 builds stay on the
  channel for the consumers that still pin it: all eight feedstock variants
  on linux-64, and the two aarch64 ones. Don't upload the noarch
  `root_cxx_standard` marker: it is identical to conda-forge's and would
  shadow it on every platform. That also means a ROOT upgrade
  (`variant-drift` PR) needs this rebuilt at the new version first.
  osx-arm64 uses conda-forge's ROOT, which there stops at 6.40.04.

Pythia doesn't keep ABI between releases. conda-forge's pythia8 pins its
run_export to the release (`>=8.318,<8.319.0a0`), and every package here that
links pythia8 is built against conda-forge's, so it keeps 8.318 at runtime.
When conda-forge moves to a new release, rebuild ROOT by hand (`pixi run
build-root`) first, then bump `build.number` in every recipe with `pythia8`
in `host:`.

The ship channel comes first and solves use strict channel priority. ROOT
has to wait until conda-forge ships 6.42, with its 6.40.04 and 6.42 builds
linking the same pythia8 as ours. phlex, shipdatamodel, field-service and
shannon need 6.42, which only the ship channel has today, and while any of
our `root_base` builds is on the channel, strict priority hides all of
conda-forge's. So the 6.40.04 and 6.42.00 builds go together: delete
`recipes-manual/root` and its table row, delete the ship-channel root_base
and root builds with `scripts/delete-channel-builds.py --package root --package root_base`
(dry-run first, then `--confirm --reindex` with `PREFIX_API_KEY` set; a UI yank leaves them in
the repodata), then refresh the lockfiles. Consumers need no
rebuild, since their `root_base` pins accept conda-forge's 6.40.04 and
6.42.00.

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
chain (genie, pythia6, rootegpythia6). osx-arm64 gets the part of the stack
that doesn't need ROOT 6.42: shipgeometry, shipgeometryservice, mp-units,
ship-random and the GENIE chain on ROOT 6.40.04. conda-forge doesn't build
ROOT 6.42 for osx-arm64 yet, so aegir, aegir-genie, shannon, trout, phlex,
shipdatamodel and field-service skip osx for now, as do the 6.42.00 variants
of genie and rootegpythia6. `nightly-main.yml` marks shipdatamodel and
field-service `no_osx` for the same reason. Drop the skips and the `no_osx`
flags once conda-forge has ROOT 6.42 there. `build.yml` runs one native job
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

genie and rootegpythia6 also skip their cxx20 variant on macOS: it only
serves the linux-64 FairShip stack, and the Amaru packages that link ROOT
are cxx23.

Library tests use `rattler-build`'s `package_contents:` (`lib:`) for ordinary
shared libraries, which resolves `.dylib` on macOS and `.so` on Linux
automatically (accepting versioned or unprefixed names as well). CMake `MODULE`
libraries, such as the phlex plugins, keep the `.so` suffix on macOS too, so
they are listed under `files:` (`lib/lib*.so`).

### Build conventions and linking checks

- **Ninja generator**: CMake recipes build with `-G Ninja` and depend on
  `ninja` instead of `make` (only non-CMake builds like `genie` and `photospp`,
  plus the temporary `recipes/phlex` conda-forge override, keep `make`).
- **Overlinking (`build.dynamic_linking.overlinking_behavior: error`)**:
  enabled on standalone library recipes (`pythia6`, `rootegpythia6`, `genfit`,
  `geant3`, `shipdatamodel`, `shipgeometry`, `shipgeometryservice`, `shannon`,
  `npdb-client` — inherited by `python-npdb-client` — and `photospp`). It is
  intentionally omitted on:
  - `field-service`, where `rattler-build` 0.81 has a false positive on
    staging-inherited outputs (flagging `libc.so.6` and sibling subpackages);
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
`run_exports`. Most ROOT-linking recipes here build two variants, driven by
two keys in their `variants.yaml`:

- `root_cxx_standard` (`"20"` / `"23"`) is a variant key: it is folded into
  the package hash, constrains the `root_base` build selected in `host:`, and
  — where the package compiles with an explicit standard — is read by
  `build.sh` as `$root_cxx_standard`. cxx20 serves consumers of the default
  ROOT builds (e.g. FairShip); cxx23 serves the phlex/aegir stack (phlex pins
  `root_cxx_standard ==23`).
- `root_base` must be pinned explicitly as well. A bare
  `root_base` host spec resolves, under `root_cxx_standard` 23, to the legacy
  pre-cxx-split `root_base` 6.36.06 — that build declares no
  `root_cxx_standard` dependency, so it spuriously satisfies the C++23 marker
  and the solver prefers it. Pinning keeps every recipe on the same ROOT
  series, as conda-forge's global `root_base` pin does. Two series are
  current. The FairShip stack (fairroot, fairship, geant3, genfit, photospp)
  pins `6.40.04`, because conda-forge's vmc, vgm and geant4-vmc are only built
  against 6.40. The Amaru stack is on our `6.42.00` (shipdatamodel and phlex
  pin it). genie and rootegpythia6 serve both and list both values, so each
  is built against each. `recipes-dev/phlex` is not part of the lockstep: it
  keeps its own series pin (`6.42`), matched to the Amaru stack's lock files.

Because `root_base` is pinned by us rather than tracked to conda-forge, a
rebuild reproduces the same pin — so the channel-drift check reports it apart
from genuine stale pins and the `recipes` leg never bumps `build.number` for
it. When conda-forge's pinning moves past the pin, the `variants` leg opens a
separate `variant-drift` PR advancing it across every `variants.yaml` under
`recipes/` at once, together with a `build.number` bump so the rebuilt
packages strictly supersede the old-variant builds instead of tying with them.
That PR is a real ROOT upgrade rather than a routine refresh, so review it on
its own merits. Every published
ROOT-linking recipe carries the pin, rootegpythia6 included: fairship and genie list
rootegpythia6 in `host:` and pin `root_base` themselves, so a rootegpythia6
left to float to conda-forge's current ROOT either makes their host env
unsolvable or sends the solver back to a pre-`root_base` build from the
channel. `ci/check-variant-lockstep.py` enforces that at review time: every
`root_base` value a recipe pins must be among the values of each ROOT-linking
recipe in its `host:`. It runs as a prek hook and needs no network access.
While genie and rootegpythia6 list two values, the channel-drift check treats
`root_base` as a build matrix and opens no `variant-drift` PR for it; ROOT
upgrades go through `recipes-manual/root` first anyway.

For packages whose upstream build system sets no explicit C++ standard
(photospp's autotools, GENIE's perl configure — both inherit ROOT's standard
via `root-config`), there is no compile flag to drive; the variant only makes
the ROOT build they link against deterministic.

The C++23-only aegir stack (aegir, aegir-genie, field-service, shannon,
trout) builds a single variant and constrains ROOT in `host:` instead —
`root_base` plus `root_cxx_standard ==23` — which equally excludes the
legacy 6.36.06 build. All of them require `>=6.42`.
rootegpythia6 builds both C++ standards and both ROOT series in
`variants.yaml`, covering fairship (6.40.04) and genie (both), which link
against it.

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
  unmigrated Boost releases (`1.93`) already appear on conda-forge. Pinning
  `libboost-devel` in `global-variants.yaml` keeps every Boost-linking recipe
  aligned with conda-forge's migration. Advance the pin when conda-forge's
  libboost migration moves.
- **`nlohmann_json` in `host:`** (same five recipes):
  `GeoModelToolsConfig.cmake` does `find_dependency(nlohmann_json 3.12.0)`,
  but conda-forge geomodel-tools keeps nlohmann_json in host only (no run, no
  run_exports) and nlohmann_json has no run_exports of its own — so any
  package whose Config triggers `find_dependency(GeoModelTools)` at configure
  time forces consumers to list nlohmann_json in host.
  *Remove when* conda-forge geomodel-feedstock adds nlohmann_json to
  geomodel-tools' `run:`.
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
