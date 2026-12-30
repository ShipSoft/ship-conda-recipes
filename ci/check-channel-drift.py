#!/usr/bin/env python3
"""Detect ship-channel packages whose conda-forge pins have gone stale.

For every package published to the prefix.dev/ship-experiment/stable
channel we look at the build the solver would actually pick (highest
version, then highest build number) and inspect its ``depends`` entries.
When a dependency carries an upper version bound (a ``<`` / ``<=`` from an
upstream ``run_exports`` pin) and conda-forge's target for that dependency
has moved past the bound, the ship build is stale: a fresh rebuild would pin
a newer range, so the package needs rebuilding to stay co-installable with
freshly built siblings (e.g. in the dev-source workflows). The target is the
newest release, capped at conda-forge's global pinning and active migrations
where those govern the package, because that is what a rebuild resolves.

This catches drift that the binary dev-build signal misses: a free ``*``
solve simply co-selects the older, mutually-compatible builds and stays
green, hiding the fact that the channel has fallen behind conda-forge.

Some pins are ours, not conda-forge's: a dependency named by a recipe's
``variants.yaml``, or by ``global-variants.yaml`` for a recipe the key
reaches, is held at a value we choose, so a rebuild reproduces the same pin.
A ``variants.yaml`` pin advances by a lockstep bump of every file that
declares it; a global pin is only reported, and moving it is done by hand.
Those are reported separately and never trigger a ``build.number`` bump.
The same goes for a dependency the recipe caps in its own ``host:`` block
(``phlex <0.5``) below the target, and for every pin of a recipe listed in
``FROZEN_RECIPES``.

Only packages that a recipe under ``recipes/`` still builds are checked for
stale pins. Builds of retired recipes (acts-ship) may stay on the channel for
older consumers, and a rebuild here cannot refresh them.

Those no-recipe packages get a different check instead. CI lists the ship
channel before conda-forge with strict priority, so once a name is on our
channel the solver never sees conda-forge's builds of it. When conda-forge
has a build that ranks above ours (higher version, or same version and higher
build number) on the same platform, ours shadows it. That happens to packages
we upstreamed (libjsonnet). No rebuild fixes it; the old builds have to be
deleted from the channel.

Modes:
  (default)         print a report; exit 1 if any drift is found.
  --bump-recipes    additionally bump ``build.number`` once per affected
                    recipe so a rebuild PR can be opened. Recipes flagged only
                    for variant-pinned deps are skipped; a recipe whose
                    top-level ``build.number`` cannot be incremented in place
                    (e.g. it is templated) is listed for manual handling.
                    Exits 0 so the caller can open the PR.
  --bump-variants   rewrite variant pins that conda-forge has moved past, in
                    every recipe declaring them, so a lockstep-bump PR can be
                    opened. All-or-nothing per pin. Exits 0.
  --pr-body PATH    write the markdown report (used as the PR body) to PATH.

Shadowed packages fail the default mode. The bump modes still exit 0, but
write ``shadowed=<count>`` to ``$GITHUB_OUTPUT`` so the workflow can fail
after opening its PR.
"""

from __future__ import annotations

import argparse
import functools
import io
import json
import os
import re
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml
from rattler import MatchSpec, Version, VersionSpec
from recipe_parsing import host_specs, read_global_pinned_keys, read_variants, recipe_names

SHIP_REPODATA = "https://prefix.dev/ship-experiment/stable/{subdir}/repodata.json"
CONDA_FORGE_CHANNELDATA = "https://conda.anaconda.org/conda-forge/channeldata.json"
# conda-forge's global pinning (conda_build_config.yaml + active migrations).
# Libraries governed by conda-forge-pinning often have newer unmigrated
# releases in channeldata.json (e.g. libboost 1.93 while the ecosystem migrates
# to 1.90, fmt 12.2 while pinned to 12.1); capping drift targets at the active
# pinning avoids false-positive rebuild loops.
CONDA_FORGE_PINNING_TARBALL = (
    "https://github.com/conda-forge/conda-forge-pinning-feedstock"
    "/archive/refs/heads/main.tar.gz"
)
# Per-package file listing with build numbers. channeldata only carries the
# latest version, which misses a same-version rebuild (libjsonnet 0.22.0 _2),
# and the full per-subdir repodata is far too large to fetch for a few names.
CONDA_FORGE_FILES = "https://api.anaconda.org/package/conda-forge/{name}"
SUBDIRS = ("linux-64", "linux-aarch64", "osx-arm64", "noarch")
# Subdirs that may not exist on the channel yet. prefix.dev answers 404 for a
# subdir nobody has uploaded to, and for these that means "no packages", not a
# failed fetch. Each subdir stays here until its first upload lands.
OPTIONAL_SUBDIRS = frozenset({"linux-aarch64", "osx-arm64"})
RECIPES_DIR = Path("recipes")
GLOBAL_VARIANTS = Path("global-variants.yaml")

# (package, dependency) pairs to ignore, for deliberate pins that lag
# conda-forge on purpose. Keep this small and documented.
IGNORE: set[tuple[str, str]] = set()

# Dependency names to skip for ALL packages: ABI/variant-selector markers that
# are exact-pinned rather than "kept current", so conda-forge publishing a
# higher value does NOT mean a rebuild advances them:
# - eigen-abi: pinned by geomodel-core's baked eigen run_export (conda-forge
#   geomodel-core is still on eigen-abi 5.0.1.80 while conda-forge ships
#   5.0.1.100); it only advances when conda-forge rebuilds geomodel-core.
# - root_cxx_standard: C++ standard selector marker (20 vs 23); a cxx20 build
#   intentionally pins ==20 even though 23 exists on conda-forge.
IGNORE_DEPS: set[str] = {"eigen-abi", "root_cxx_standard"}

# Variant keys whose pin names a -devel or selector package while the published
# build depends on one or more runtime package names added by run_exports.
VARIANT_RUN_NAMES: dict[str, tuple[str, ...]] = {
    "libboost-devel": ("libboost-devel", "libboost"),
    "python": ("python", "python_abi"),
}

# Variant keys that should never be flagged for variant drift even if
# conda-forge's pinning moves past them. Keep small and documented.
IGNORE_VARIANT_DRIFT: set[str] = set()

# Recipes whose published builds stay as they are on purpose because a rebuild
# cannot solve. Their drift is reported but never bumped. Keyed by recipe
# directory; drop an entry once its reason goes away.
FROZEN_RECIPES: dict[str, str] = {
    # aegir-genie 0.4.0 caps aegir and shipdatamodel below 0.7, but
    # field-service 0.6.1 needs shipdatamodel 0.7. Remove with the first
    # aegir-genie release that supports shipdatamodel 0.7.
    "aegir-genie": "0.4.0 caps aegir and shipdatamodel below 0.7, which no longer solves",
}


# --- conda version ordering (delegated to rattler) --------------------------

def vcmp(a: str, b: str) -> int:
    """Compare two conda version strings, returning -1/0/1.

    Delegates to ``rattler.Version`` — the same conda ``VersionOrder``
    implementation pixi and rattler-build use — so epoch/local/dev/post
    ordering matches the solver exactly (a dev release sorts below its final
    release, a post release above it), including odd repodata versions like
    ``0.0.0.dev20260729+c457825``.
    """
    va, vb = Version(a), Version(b)
    return (va > vb) - (va < vb)


# --- matchspec upper bound --------------------------------------------------

def upper_bound(constraint: str):
    """Return (op, version) for the '<'/'<=' bound in a constraint, or None."""
    for part in constraint.split(","):
        part = part.strip()
        if part.startswith("<="):
            return "<=", part[2:].strip()
        if part.startswith("<"):
            return "<", part[1:].strip()
    return None


def exceeds(latest: str, op: str, bound: str) -> bool:
    c = vcmp(latest, bound)
    return c >= 0 if op == "<" else c > 0


def _base_version(spec: str) -> str:
    """Strip leading operators and trailing wildcards from a version spec."""
    first = spec.split(",")[0].strip()
    first = re.sub(r"^[=~!<>]+", "", first).strip()
    return re.sub(r"(?:\.\*)+$", "", first).rstrip("*.")


def stale_constraint(constraint: str, latest: str) -> bool:
    """Return True if ``constraint`` has an upper bound that ``latest`` passed.

    Handles explicit ``<`` / ``<=`` bounds as well as implicit upper bounds
    from exact (``==1.2.3``), wildcard (``1.2.*``), or compatible-release
    (``~=1.2.3``) specs, while ignoring lower-bound-only specs (``>=1.0``).
    """
    if not constraint or constraint == "*":
        return False
    if "|" in constraint:
        return all(stale_constraint(alt.strip(), latest) for alt in constraint.split("|"))
    ub = upper_bound(constraint)
    if ub:
        op, bound = ub
        return exceeds(latest, op, bound)
    try:
        vs = VersionSpec(constraint)
        v_latest = Version(latest)
    except Exception:  # noqa: BLE001 - unparseable repodata spec
        return False
    if vs.matches(v_latest) or vs.matches(Version("999999999")):
        return False
    base = _base_version(constraint)
    if not base:
        return False
    try:
        return vcmp(latest, base) > 0
    except Exception:  # noqa: BLE001
        return False


# --- data fetching ----------------------------------------------------------

def fetch_bytes(url: str, attempts: int = 3) -> bytes:
    # prefix.dev rejects the default urllib User-Agent with 403.
    req = urllib.request.Request(url, headers={"User-Agent": "ship-channel-drift/1"})
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            # A 4xx is a definite answer; only server errors are retried.
            if exc.code < 500 or attempt == attempts:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == attempts:
                raise
        time.sleep(5 * attempt)


def fetch_json(url: str, attempts: int = 3):
    return json.loads(fetch_bytes(url, attempts=attempts))


def _rank_cmp(a: dict, b: dict) -> int:
    """Order two records by version, then build_number (solver preference)."""
    order = vcmp(a["version"], b["version"])
    if order:
        return order
    an, bn = a.get("build_number", 0), b.get("build_number", 0)
    return (an > bn) - (an < bn)


def _retain(variants: list[dict], rec: dict) -> None:
    """Fold ``rec`` into the records tied at the max version/build_number."""
    if not variants:
        variants.append(rec)
        return
    order = _rank_cmp(rec, variants[0])
    if order > 0:  # strictly higher — supersede all retained ties
        variants[:] = [rec]
    elif order == 0 and all(
        v.get("build") != rec.get("build") for v in variants
    ):  # tie on version+build_number — retain distinct build strings
        variants.append(rec)


def solver_views() -> tuple[dict[str, dict[str, list[dict]]], list[str]]:
    """platform subdir -> name -> the records the solver could pick there.

    Selection runs once per solver view, i.e. each platform subdir plus
    noarch, because a solver only ever sees one platform. Ranking all subdirs
    together would let a newer linux-64 build hide a lagging linux-aarch64
    one. All records kept for a name tie at its max version/build_number.

    Returns ``(views, failed)`` where ``failed`` lists any subdir whose
    repodata could not be fetched; callers must not report a clean no-drift
    result while sources are missing. A 404 for a subdir in
    ``OPTIONAL_SUBDIRS`` counts as an empty subdir, not a failure.
    """
    fetched: dict[str, list[dict]] = {}
    failed: list[str] = []
    for subdir in SUBDIRS:
        try:
            repodata = fetch_json(SHIP_REPODATA.format(subdir=subdir))
        except Exception as exc:  # noqa: BLE001 - transient / network / 403
            if (
                subdir in OPTIONAL_SUBDIRS
                and isinstance(exc, urllib.error.HTTPError)
                and exc.code == 404
            ):
                print(f"note: no {subdir} repodata on the channel yet", file=sys.stderr)
                # Still a solver view: noarch packages install there.
                fetched[subdir] = []
                continue
            print(f"error: could not fetch {subdir} repodata: {exc}", file=sys.stderr)
            failed.append(subdir)
            continue
        records = {**repodata.get("packages", {}), **repodata.get("packages.conda", {})}
        # Remember where each file is stored: a noarch record shows up in
        # every platform view, but deleting it means deleting from noarch.
        for rec in records.values():
            rec.setdefault("subdir", subdir)
        fetched[subdir] = list(records.values())

    noarch = fetched.get("noarch", [])
    views: dict[str, dict[str, list[dict]]] = {}
    for subdir, records in fetched.items():
        if subdir == "noarch":
            continue
        view = views[subdir] = {}
        for rec in records + noarch:
            _retain(view.setdefault(rec["name"], []), rec)
    return views, failed


def merge_views(views: dict[str, dict[str, list[dict]]]) -> dict[str, list[dict]]:
    """Merge per-view picks, keeping a noarch record several views share once."""
    picked: dict[str, list[dict]] = {}
    for view in views.values():
        for name, variants in view.items():
            merged = picked.setdefault(name, [])
            merged += [r for r in variants if all(r is not m for m in merged)]
    return picked


def latest_builds() -> tuple[dict[str, list[dict]], list[str]]:
    """name -> the records the solver could pick, on any platform."""
    views, failed = solver_views()
    return merge_views(views), failed


# Match ONLY list-item lines gated strictly to Windows: ``win`` (or win32/win64)
# alone or and-ed with further terms, e.g. ``# [win and not arm64]``. Never key
# lines, and never a selector with ``or`` or a leading ``not``, such as
# ``# [unix or win]``, ``# [win and x86_64 or linux]`` or ``# [not win]``,
# which also apply on Linux or macOS.
_WIN_VALUE_LINE = re.compile(
    r"^\s+-.*#\s*\[\s*win(?:32|64)?(?:\s+and\s+(?:not\s+)?\w+)*\s*\]\s*$"
)


def _parse_pinning_yaml(text: str, source: str = "<pinning>") -> dict[str, list[str]]:
    """Extract key -> [version, ...] from a conda-forge-pinning YAML file.

    Drops strictly Windows-only list items and skips paused migration files.
    """
    filtered = "\n".join(
        line for line in text.splitlines() if not _WIN_VALUE_LINE.match(line)
    )
    try:
        data = yaml.load(filtered, Loader=yaml.BaseLoader)
    except yaml.YAMLError as exc:
        print(f"warning: skipping malformed pinning file {source}: {exc}", file=sys.stderr)
        return {}
    if not isinstance(data, dict):
        return {}
    migrator = data.get("__migrator")
    if isinstance(migrator, dict) and str(migrator.get("paused", "")).lower() == "true":
        return {}
    if str(data.get("paused", "")).lower() == "true":
        return {}
    out: dict[str, list[str]] = {}
    for key, val in data.items():
        if key in ("__migrator", "migrator_ts", "zip_keys", "pin_run_as_build"):
            continue
        if isinstance(val, list):
            out[str(key)] = [str(v) for v in val if isinstance(v, str)]
    return out


def parse_conda_forge_pinning(tarball_bytes: bytes) -> dict[str, str]:
    """Return ``pkg_name -> highest pinned version`` from a pinning tarball.

    Combines ``recipe/conda_build_config.yaml`` with all active (non-paused)
    ``recipe/migrations/*.yaml`` files, taking the maximum valid version
    across all non-Windows entries (platform-agnostic across Linux/macOS).
    Keys are normalized to conda package names (both raw ``foo_bar`` and
    hyphenated ``foo-bar``), and ``-devel`` keys also supply a fallback target
    for the matching runtime library (e.g. ``libboost_devel`` -> ``libboost``).
    """
    raw_pins: dict[str, list[str]] = {}
    with tarfile.open(fileobj=io.BytesIO(tarball_bytes), mode="r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = member.name
            is_cbc = name.endswith("/recipe/conda_build_config.yaml")
            is_mig = "/recipe/migrations/" in name and name.endswith((".yaml", ".yml"))
            if not (is_cbc or is_mig):
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue
            for key, vals in _parse_pinning_yaml(
                fh.read().decode("utf-8"), source=name
            ).items():
                raw_pins.setdefault(key, []).extend(vals)

    best: dict[str, str] = {}
    for key, vals in raw_pins.items():
        valid = []
        for v in vals:
            tok = v.strip().split()[0] if v.strip() else ""
            if not tok or not tok[0].isdigit():
                continue
            try:
                Version(tok)
            except Exception:  # noqa: BLE001 - non-version variant value
                continue
            valid.append(tok)
        if not valid:
            continue
        top = max(valid, key=Version)
        for alias in (key, key.replace("_", "-")):
            prev = best.get(alias)
            if prev is None or vcmp(top, prev) > 0:
                best[alias] = top

    # Map -devel pins (e.g. libboost-devel, tbb-devel) to the runtime library
    # name when the runtime library has no pin of its own.
    for key, ver in list(best.items()):
        if key.endswith("-devel"):
            runtime = key.removesuffix("-devel")
            if runtime not in best:
                best[runtime] = ver
    return best


def newest_in_series(files: list[dict] | None, pin: str) -> str | None:
    """Highest version among ``files`` that matches ``pin.*``, or None.

    Only builds for a platform we build (``SUBDIRS``, noarch included) count:
    a Windows-only release is not something a rebuild here can pick up.
    """
    series = VersionSpec(f"{pin}.*")
    best = None
    for f in files or []:
        if f.get("subdir") not in SUBDIRS:
            continue
        try:
            v = Version(f["version"])
        except Exception:  # noqa: BLE001 - odd version string in the listing
            continue
        if series.matches(v) and (best is None or v > best):
            best = v
    return str(best) if best is not None else None


def apply_pinning(
    cf: dict[str, str], pinning: dict[str, str], files_for=None, needed=None
) -> dict[str, str]:
    """Cap ``cf`` versions at conda-forge's active pinning where governed.

    If ``cf[name]`` stays within ``pinning[name].*`` (e.g. pinning ``"2023"``
    and latest ``"2023.1.0"``), keep the exact latest version. If ``cf[name]``
    has jumped past the active pinning (unmigrated release, e.g. ``1.93.0`` vs
    ``1.90`` or ``12.2.1`` vs ``12.1``), the target is the newest release in
    the pinned series, so an in-series patch is still tracked. ``files_for``
    lists conda-forge's builds of a name (``conda_forge_files``); without it,
    or when the series has no build, the target is the pin itself.
    ``needed`` limits the listings to names the report reads; every other
    capped name gets the pin, so an unrelated listing can't fail the run.
    """
    out = dict(cf)
    for name, pin in pinning.items():
        latest = out.get(name)
        if not latest:
            continue
        try:
            past = not VersionSpec(f"{pin}.*").matches(Version(latest)) and vcmp(latest, pin) > 0
        except Exception:  # noqa: BLE001 - unparseable pin or version
            continue
        if not past:
            continue
        # A failed listing propagates: main() refuses to report on partial data.
        lookup = files_for and (needed is None or name in needed)
        in_series = newest_in_series(files_for(name), pin) if lookup else None
        out[name] = in_series or pin
    return out


def conda_forge_pinning_versions() -> dict[str, str]:
    return parse_conda_forge_pinning(fetch_bytes(CONDA_FORGE_PINNING_TARBALL))


def conda_forge_versions(needed: set[str] | None = None) -> dict[str, str]:
    """conda-forge targets by name; see ``apply_pinning`` for ``needed``."""
    data = fetch_json(CONDA_FORGE_CHANNELDATA)
    raw = {name: meta.get("version") for name, meta in data.get("packages", {}).items()}
    pinning = conda_forge_pinning_versions()
    return apply_pinning(raw, pinning, files_for=conda_forge_files, needed=needed)


def _dep_name(dep: str) -> str:
    try:
        return MatchSpec(dep).name.normalized
    except Exception:  # noqa: BLE001 - fallback for odd specs
        return dep.split()[0]


def report_names(ship: dict[str, list[dict]]) -> set[str]:
    """Names whose conda-forge target the report can read.

    The dependencies of our channel builds, every ``variants.yaml`` and
    ``global-variants.yaml`` key, and the runtime names those keys hold.
    """
    names = {
        _dep_name(dep)
        for recs in ship.values()
        for rec in recs
        for dep in rec.get("depends", [])
    }
    files = [r.parent / "variants.yaml" for r in RECIPES_DIR.glob("*/recipe.yaml")]
    files.append(GLOBAL_VARIANTS)
    for path in files:
        if path.is_file():
            for key in read_variants(path):
                names.add(key)
                names.update(VARIANT_RUN_NAMES.get(key, ()))
    return names


def conda_forge_files(name: str) -> list[dict] | None:
    """conda-forge's builds of ``name`` as repodata-like records.

    Only builds the default channel serves count: those labelled ``main``
    and not also ``broken``. Anything else is invisible to the solver, so it
    cannot be shadowed.

    Returns None when conda-forge has no such package (anaconda.org answers
    404); other errors propagate.
    """
    try:
        data = fetch_json(CONDA_FORGE_FILES.format(name=name))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return [
        {
            "name": name,
            "version": f["version"],
            "build": f["attrs"]["build"],
            "build_number": f["attrs"].get("build_number", 0),
            "subdir": f["attrs"]["subdir"],
        }
        for f in data.get("files", [])
        if "main" in f.get("labels", []) and "broken" not in f.get("labels", [])
    ]


# --- recipe mapping / build-number bump -------------------------------------

def recipe_name_map() -> dict[str, Path]:
    """package/output name -> recipe.yaml path (for rebuild bumps)."""
    mapping: dict[str, Path] = {}
    for recipe in sorted(RECIPES_DIR.glob("*/recipe.yaml")):
        for name in recipe_names(recipe):
            mapping.setdefault(name, recipe)
    return mapping


def drop_retired(
    ship: dict[str, list[dict]], mapping: dict[str, Path]
) -> tuple[dict[str, list[dict]], list[str]]:
    """Split channel packages into those a recipe builds and the rest.

    Returns ``(kept, dropped)``; ``dropped`` names channel packages with no
    recipe in this repo, which a rebuild cannot fix.
    """
    kept = {name: recs for name, recs in ship.items() if name in mapping}
    return kept, sorted(ship.keys() - kept.keys())


def global_key_reaches(recipe: Path, key: str) -> bool:
    """Whether a ``global-variants.yaml`` key applies to this recipe's build.

    rattler-build only substitutes a variant into a dependency listed bare
    (``- root_base``). A recipe that names the key in ``host:`` only with a
    version (``root_base >=6.42``, as the aegir stack does) solves it freely,
    so a rebuild does refresh that pin. Keys the recipe doesn't name at all
    (compilers, ``c_stdlib``) are taken to apply.
    """
    specs = _recipe_host_specs(recipe).get(key)
    return not specs or any(not spec for spec in specs)


@functools.lru_cache(maxsize=None)
def variant_pinned_deps(recipe: Path) -> frozenset[str]:
    """Dependency names this recipe pins in its own variants.yaml or globally.

    conda-forge moving past such a pin does not make the published build
    stale in a way a rebuild fixes: the rebuild reproduces the same pin. A
    key with several values is a build matrix, not a pin, so it is left out:
    a matrix over a real dependency (e.g. ``python``) must still flag drift.
    A global key counts only where it reaches the recipe
    (``global_key_reaches``).
    """
    pinned = {
        dep
        for key in read_global_pinned_keys(GLOBAL_VARIANTS)
        if global_key_reaches(recipe, key)
        for dep in VARIANT_RUN_NAMES.get(key, (key,))
    }
    variants = recipe.parent / "variants.yaml"
    if variants.is_file():
        pinned.update(
            dep
            for key, vals in read_variants(variants).items()
            if len(vals) == 1
            for dep in VARIANT_RUN_NAMES.get(key, (key,))
        )
    return frozenset(pinned)


@functools.lru_cache(maxsize=None)
def _recipe_host_specs(recipe: Path) -> dict[str, list[str]]:
    return host_specs(recipe) if recipe.is_file() else {}


def recipe_caps(recipe: Path, dep: str, target: str) -> bool:
    """True when the recipe's own ``host:`` spec for ``dep`` excludes ``target``.

    A cap such as ``phlex >=0.4.1,<0.5`` or ``acts-core 48.*`` keeps a rebuild
    on the old series, so it reproduces the same run_exports pin. The runtime
    name in ``depends`` is matched against its ``-devel`` host name too
    (``tbb`` against ``tbb-devel``), as are the -devel names in
    VARIANT_RUN_NAMES.
    """
    names = [dep, f"{dep}-devel"] + [
        k for k, v in VARIANT_RUN_NAMES.items() if dep in v and k != dep
    ]
    specs = _recipe_host_specs(recipe)
    for name in names:
        for spec in specs.get(name, []):
            if not spec or spec == "*":
                continue
            try:
                if not VersionSpec(spec).matches(Version(target)):
                    return True
            except Exception:  # noqa: BLE001 - templated or odd spec
                continue
    return False


def hold_reason(recipe: Path | None, dep: str, target: str) -> str | None:
    """Why a rebuild would not refresh this pin, or None if it would.

    ``frozen``: the recipe is in FROZEN_RECIPES. ``variants``: the pin comes
    from our ``variants.yaml`` / ``global-variants.yaml``. ``recipe``: the
    recipe's own ``host:`` spec caps the dependency below the target.
    """
    if recipe is None:
        return None
    if recipe.parent.name in FROZEN_RECIPES:
        return "frozen"
    if dep in variant_pinned_deps(recipe):
        return "variants"
    if recipe_caps(recipe, dep, target):
        return "recipe"
    return None


def variant_pins() -> tuple[dict[str, tuple[str, list[Path]]], dict[str, dict[str, list[Path]]]]:
    """Return ``(pins, inconsistent)`` across every recipe's variants.yaml.

    ``pins`` maps a variant key that carries exactly one value in every recipe
    declaring it to ``(value, recipes)`` — a deliberate pin we can advance.
    A key with more than one value anywhere is a build matrix (root_cxx_standard,
    genie_hadronization), not a pin, and is excluded everywhere.

    ``inconsistent`` maps a single-valued key whose recipes disagree on the
    value to ``{value: recipes}``. That is a half-finished lockstep bump, not
    something to bump again, so it is reported rather than acted on.
    """
    values: dict[str, dict[str, list[Path]]] = {}
    matrix: set[str] = set()
    for recipe in sorted(RECIPES_DIR.glob("*/recipe.yaml")):
        variants = recipe.parent / "variants.yaml"
        if not variants.is_file():
            continue
        for key, vals in read_variants(variants).items():
            if len(vals) != 1:
                matrix.add(key)
                continue
            values.setdefault(key, {}).setdefault(vals[0], []).append(recipe)

    pins: dict[str, tuple[str, list[Path]]] = {}
    inconsistent: dict[str, dict[str, list[Path]]] = {}
    for key, by_value in values.items():
        if key in matrix:
            continue
        if len(by_value) == 1:
            value, recipes = next(iter(by_value.items()))
            pins[key] = (value, recipes)
        else:
            inconsistent[key] = by_value
    return pins, inconsistent


def rewrite_variant_pin(path: Path, key: str, old: str, new: str) -> str | None:
    """Return variants.yaml text with ``key``'s value ``old`` -> ``new``.

    Returns None when the pin is not present as expected, so callers can treat
    a lockstep rewrite as all-or-nothing. Accepts the same trailing comments
    as ``read_variants`` and keeps them, along with the value's quoting.
    """
    lines = path.read_text().splitlines(keepends=True)
    in_key = False
    for i, line in enumerate(lines):
        body = line.rstrip("\n")
        if re.match(rf"^{re.escape(key)}:(?:\s+#.*)?\s*$", body):
            in_key = True
            continue
        if not in_key:
            continue
        m = re.match(r"^(\s+-\s*)([\"']?)(.+?)([\"']?)(\s+#.*)?\s*$", body)
        if m:
            if m.group(3) != old:
                return None
            comment = m.group(5) or ""
            lines[i] = f"{m.group(1)}{m.group(2)}{new}{m.group(4)}{comment}\n"
            return "".join(lines)
        if body and not body.startswith((" ", "\t")):
            in_key = False
    return None


def bump_build_number(recipe: Path) -> int | None:
    """Increment the single top-level build.number; return the new value.

    ``^build:`` is anchored at column 0, so the nested (indented) ``build:``
    blocks of a multi-output recipe are never matched and the one top-level
    number — which governs every output — is the one bumped. Returns None when
    there is nothing to increment in place (e.g. a templated
    ``number: ${{ build_number }}``), leaving that recipe for manual handling.
    """
    lines = recipe.read_text().splitlines(keepends=True)
    in_build = False
    for i, line in enumerate(lines):
        body = line.rstrip("\n")
        if re.match(r"^build:\s*$", body):
            in_build = True
            continue
        if in_build:
            if body and not body.startswith((" ", "\t")):
                in_build = False  # left the build block
                continue
            m = re.match(r"^(\s*)number:\s*(\d+)(\s*#.*)?\s*$", body)
            if m:
                new = int(m.group(2)) + 1
                comment = m.group(3) or ""
                lines[i] = f"{m.group(1)}number: {new}{comment}\n"
                recipe.write_text("".join(lines))
                return new
    return None


# --- main -------------------------------------------------------------------

def detect(ship: dict[str, list[dict]], cf: dict[str, str]) -> list[tuple]:
    rows = []
    for name, variants in sorted(ship.items()):
        for rec in variants:
            for dep in rec.get("depends", []):
                try:
                    ms = MatchSpec(dep)
                    dep_name = ms.name.normalized
                    constraint = ms.version or ""
                except Exception:  # noqa: BLE001 - fallback for odd specs
                    tokens = dep.split()
                    dep_name = tokens[0]
                    constraint = tokens[1] if len(tokens) > 1 else ""
                if dep_name in IGNORE_DEPS or (name, dep_name) in IGNORE:
                    continue
                latest = cf.get(dep_name)
                if not latest:  # not a conda-forge package (e.g. another ship pkg)
                    continue
                if stale_constraint(constraint, latest):
                    rows.append((name, rec, dep_name, constraint, latest))
    return rows


def detect_variant_drift(
    pins: dict[str, tuple[str, list[Path]]], cf: dict[str, str]
) -> list[tuple]:
    """Variant pins conda-forge has moved past; these need a lockstep bump."""
    rows = []
    for key, (value, recipes) in sorted(pins.items()):
        if key in IGNORE_VARIANT_DRIFT:
            continue
        latest = cf.get(key)
        if not latest:  # not a conda-forge package (e.g. genie_hadronization)
            continue
        try:
            ms = MatchSpec(f"{key} {value}")
        except Exception:  # noqa: BLE001 - non-matchspec variant value
            continue
        # Values carrying a build selector (e.g. ``3.14.* *_cp314``) pick a
        # target interpreter/ABI rather than a plain version that can be
        # rewritten to ``latest``.
        if ms.build is not None:
            continue
        ver = ms.version
        if not ver or ver == "*":
            continue
        # Bare variant values act as prefix pins in rattler-build (``"12"``
        # means ``12.*``), so patch/minor releases within the prefix are not
        # drift. Inspect the raw value before MatchSpec normalizes bare
        # versions into ``==<v>``.
        raw_ver = value.strip().split()[0]
        spec_str = (
            raw_ver
            if ("*" in raw_ver or any(c in raw_ver for c in "<>!=~"))
            else f"{raw_ver}.*"
        )
        try:
            if VersionSpec(spec_str).matches(Version(latest)):
                continue
        except Exception:  # noqa: BLE001
            continue
        base = _base_version(raw_ver)
        if base and vcmp(latest, base) > 0:
            rows.append((key, value, latest, recipes))
    return rows


def detect_global_variant_drift(cf: dict[str, str]) -> list[tuple[str, str, str]]:
    """Report-only check for unconditional pins in ``global-variants.yaml``.

    Compares single-valued unconditional pins (e.g. ``geant4``,
    ``libboost-devel``) against conda-forge's effective target so maintainers
    see when conda-forge's migration advances. Never auto-rewritten because
    moving global pins (such as Geant4) is a deliberate decision.
    """
    if not GLOBAL_VARIANTS.is_file():
        return []
    rows: list[tuple[str, str, str]] = []
    for key, vals in sorted(read_variants(GLOBAL_VARIANTS).items()):
        if len(vals) != 1 or key in IGNORE_VARIANT_DRIFT:
            continue
        target = cf.get(key)
        if not target:
            continue
        value = vals[0]
        raw_ver = value.strip().split()[0]
        spec_str = (
            raw_ver
            if ("*" in raw_ver or any(c in raw_ver for c in "<>!=~"))
            else f"{raw_ver}.*"
        )
        try:
            if VersionSpec(spec_str).matches(Version(target)):
                continue
        except Exception:  # noqa: BLE001
            continue
        base = _base_version(raw_ver)
        if base and vcmp(target, base) > 0:
            rows.append((key, value, target))
    return rows


def detect_shadowed(
    views: dict[str, dict[str, list[dict]]],
    names: list[str],
    files_for=None,
) -> tuple[list[tuple], list[str]]:
    """No-recipe channel packages hiding a newer conda-forge build.

    Compares, per solver view, our pick for each name against conda-forge's
    best build on the same platform (or noarch). Returns ``(rows, failed)``:
    rows are ``(name, subdir, ship_record, conda_forge_record)`` and
    ``failed`` names packages whose conda-forge listing could not be fetched.
    """
    files_for = files_for or conda_forge_files
    rows, failed = [], []
    for name in names:
        try:
            files = files_for(name)
        except Exception as exc:  # noqa: BLE001 - network / 403 / bad JSON
            print(f"error: could not list conda-forge builds of {name}: {exc}",
                  file=sys.stderr)
            failed.append(name)
            continue
        if not files:  # not on conda-forge (e.g. acts-ship)
            continue
        picks, hits = {}, []
        for subdir, view in sorted(views.items()):
            ours = view.get(name)
            if not ours:
                continue
            picks[subdir] = ours[0]
            theirs = [f for f in files if f["subdir"] in (subdir, "noarch")]
            if not theirs:
                continue
            best = max(theirs, key=functools.cmp_to_key(_rank_cmp))
            if _rank_cmp(best, ours[0]) > 0:
                hits.append((subdir, ours[0], best))
        shadowed_on = {subdir for subdir, _, _ in hits}
        for subdir, rec, best in hits:
            # A noarch build is one file in every view. If conda-forge only
            # replaces it on some platforms, deleting it would also take it
            # away from the others, so record where it is still the pick.
            keep_on = sorted(
                s for s, pick in picks.items()
                if pick is rec and s not in shadowed_on
            )
            if keep_on:
                rec = {**rec, "keep_on": keep_on}
            rows.append((name, subdir, rec, best))
    return rows, failed


def split_rows(rows: list[tuple]) -> tuple[list[tuple], list[tuple], list[tuple], list[tuple]]:
    """Partition rows by ``hold_reason``.

    Returns ``(stale, pinned, capped, frozen)``: a rebuild refreshes
    ``stale``; ``pinned`` is held by our variants, ``capped`` by a recipe's
    own ``host:`` spec, and ``frozen`` belongs to a recipe in FROZEN_RECIPES.
    """
    mapping = recipe_name_map()
    buckets: dict[str | None, list[tuple]] = {
        None: [], "variants": [], "recipe": [], "frozen": []}
    for row in rows:
        name, _rec, dep_name, _constraint, target = row
        buckets[hold_reason(mapping.get(name), dep_name, target)].append(row)
    return buckets[None], buckets["variants"], buckets["recipe"], buckets["frozen"]


def _dep_table(rows: list[tuple]) -> list[str]:
    lines = [
        "| Ship build | Dependency | Pinned range | conda-forge target |",
        "|------------|------------|--------------|--------------------|",
    ]
    for name, rec, dep, constraint, latest in rows:
        build = f"{name} {rec['version']} `{rec.get('build', rec.get('build_number', 0))}`"
        lines.append(f"| {build} | {dep} | `{constraint}` | {latest} |")
    return lines


# The report always describes the whole picture — each half explains the other,
# and the variant-pinned table is at once why some recipes are not bumped and
# why the variant PR exists. But a given run only acts on one half, so say up
# front which, or a reader takes the tables for this PR's scope.
SCOPE_NOTES = {
    "recipes": (
        "**This PR bumps `build.number` only.** Pins held by our own "
        "`variants.yaml` are listed below for context but advanced separately, "
        "on the `variant-drift` branch."
    ),
    "variants": (
        "**This PR advances variant pins only.** Stale conda-forge pins are "
        "listed below for context but rebuilt separately, on the "
        "`channel-drift` branch."
    ),
}


def render(
    rows: list[tuple],
    variant_rows: list[tuple],
    inconsistent: dict[str, dict[str, list[Path]]],
    scope: str | None = None,
    shadowed: list[tuple] = (),
    global_variant_rows: list[tuple[str, str, str]] = (),
) -> str:
    lines = ["# Channel drift check", ""]
    if (
        not rows
        and not variant_rows
        and not inconsistent
        and not shadowed
        and not global_variant_rows
    ):
        lines.append("No stale conda-forge pins found in the ship channel. ✅")
        return "\n".join(lines) + "\n"
    if scope:
        lines += [SCOPE_NOTES[scope], ""]

    stale, pinned, capped, frozen = split_rows(rows)

    if stale:
        pkgs = sorted({name for name, *_ in stale})
        lines += [
            f"Found **{len(stale)}** stale pin(s) across **{len(pkgs)}** ship "
            "package(s). conda-forge has moved past these ranges; rebuild (bump "
            "`build.number`) to refresh the pins and keep the packages "
            "co-installable with fresh source builds.",
            "",
            *_dep_table(stale),
            "",
        ]

    if pinned:
        pkgs = sorted({name for name, *_ in pinned})
        lines += [
            "## Pins held by our own `variants.yaml` / `global-variants.yaml`",
            "",
            f"**{len(pinned)}** pin(s) across **{len(pkgs)}** package(s) are held "
            "at a value this repo chooses, not tracked to conda-forge. A rebuild "
            "reproduces them unchanged, so these do **not** justify a "
            "`build.number` bump — advance them by bumping the pin deliberately.",
            "",
            *_dep_table(pinned),
            "",
        ]

    if capped:
        pkgs = sorted({name for name, *_ in capped})
        lines += [
            "## Pins capped by our own recipes",
            "",
            f"**{len(capped)}** pin(s) across **{len(pkgs)}** package(s) are "
            "capped by the recipe's own `host:` spec (e.g. `phlex <0.5`), so a "
            "rebuild reproduces them. Lift the cap in the recipe to advance "
            "them; no `build.number` bump is made for these.",
            "",
            *_dep_table(capped),
            "",
        ]

    if frozen:
        lines += [
            "## Frozen recipes",
            "",
            "These recipes are listed in `FROZEN_RECIPES` in "
            "`ci/check-channel-drift.py` because a rebuild cannot solve. "
            "Their drift is shown but never bumped.",
            "",
        ]
        mapping = recipe_name_map()
        for recipe_name in sorted({mapping[name].parent.name for name, *_ in frozen}):
            lines.append(f"- `{recipe_name}`: {FROZEN_RECIPES[recipe_name]}")
        lines += ["", *_dep_table(frozen), ""]

    if variant_rows:
        lines += [
            "## Variant pins behind conda-forge",
            "",
            "Bump these in lockstep across every `variants.yaml` that declares "
            "them, together with a `build.number` bump so the rebuilt packages "
            "supersede the old-variant builds instead of tying with them.",
            "",
            "| Variant | Pinned | conda-forge target | Recipes |",
            "|---------|--------|--------------------|---------|",
        ]
        for key, value, latest, recipes in variant_rows:
            names = ", ".join(sorted(r.parent.name for r in recipes))
            lines.append(f"| `{key}` | {value} | {latest} | {names} ({len(recipes)}) |")
        lines.append("")

    if global_variant_rows:
        lines += [
            "## Global pins behind conda-forge (`global-variants.yaml`)",
            "",
            "These global pins are behind conda-forge's current target. They "
            "are reported for visibility and never bumped automatically.",
            "",
            "| Variant | Pinned | conda-forge target |",
            "|---------|--------|--------------------|",
        ]
        for key, value, target in global_variant_rows:
            lines.append(f"| `{key}` | {value} | {target} |")
        lines.append("")

    if inconsistent:
        lines += [
            "## Inconsistent variant pins",
            "",
            "These keys are pinned to different values in different recipes — "
            "usually a lockstep bump that stopped half-way. Reconcile them by "
            "hand; they are not bumped automatically.",
            "",
        ]
        for key, by_value in sorted(inconsistent.items()):
            for value, recipes in sorted(by_value.items()):
                names = ", ".join(sorted(r.parent.name for r in recipes))
                lines.append(f"- `{key}` = {value}: {names}")
        lines.append("")

    if shadowed:
        lines += [
            "## Shadowing conda-forge",
            "",
            "No recipe here builds these any more, but their old builds are "
            "still on the ship channel. The channel comes first with strict "
            "priority, so the solver never sees the newer conda-forge build. "
            "Neither PR fixes this: delete every build of the package in the "
            "subdir it is stored in with `scripts/delete-channel-builds.py "
            "--package <name> --subdir <subdir>` (re-run with `--confirm` "
            "after checking the dry-run output; UI yanking leaves builds in "
            "`repodata.json`). A build marked *keep* is a noarch build "
            "that conda-forge doesn't replace on every platform; deleting it "
            "would remove the package from the platforms listed, so don't.",
            "",
            "| Package | Solver platform | Ship build (stored in) | conda-forge build |",
            "|---------|-----------------|------------------------|-------------------|",
        ]
        for name, platform, ours, theirs in shadowed:
            stored = ours.get("subdir", platform)
            if ours.get("keep_on"):
                stored += "; *keep*: still needed on " + ", ".join(ours["keep_on"])
            lines.append(
                f"| {name} | {platform} | {ours['version']} `{ours.get('build', '')}` "
                f"({stored}) | {theirs['version']} `{theirs['build']}` |"
            )
        lines.append("")

    return "\n".join(lines) + "\n"


def group_by_recipe(rows: list[tuple]) -> dict[Path, dict[str, set[str]]]:
    """Collapse rows onto their owning recipe.

    Several outputs of one recipe (field-service-core, field-service-tools, …)
    map to the same recipe.yaml. Grouping on the recipe rather than the package
    name is what keeps a bump at +1 instead of +1 per flagged output. Rows
    come from packages ``drop_retired`` kept, so every name has a recipe.
    """
    mapping = recipe_name_map()
    grouped: dict[Path, dict[str, set[str]]] = {}
    for name, _rec, dep_name, *_ in rows:
        entry = grouped.setdefault(mapping[name], {"pkgs": set(), "deps": set()})
        entry["pkgs"].add(name)
        entry["deps"].add(dep_name)
    return grouped


def bump_affected(rows: list[tuple]) -> str:
    """Bump build.number once per affected recipe; return a summary."""
    stale, pinned, capped, frozen = split_rows(rows)
    grouped = group_by_recipe(stale)
    bumped, manual = [], []
    for recipe, entry in sorted(grouped.items()):
        pkgs = ", ".join(sorted(entry["pkgs"]))
        new = bump_build_number(recipe)
        if new is None:
            manual.append((pkgs, recipe.parent.name))
        else:
            bumped.append((pkgs, recipe.parent.name, new))
    pinned = [
        (", ".join(sorted(e["pkgs"])), r.parent.name, sorted(e["deps"]))
        for r, e in sorted(group_by_recipe(pinned + capped + frozen).items())
        if r not in grouped
    ]

    out = ["", "## Rebuild actions", ""]
    if bumped:
        out.append("Bumped `build.number` (rebuilds on merge):")
        out += [f"- `{r}` → build {n} ({p})" for p, r, n in bumped]
        out.append("")
    if manual:
        out.append("Needs manual rebuild (no bumpable top-level `build.number`):")
        out += [f"- `{p}` (recipe `{r}`)" for p, r in manual]
        out.append("")
    if pinned:
        out.append(
            "Not bumped — flagged only for pins a rebuild reproduces "
            "unchanged: held by our own `variants.yaml` / "
            "`global-variants.yaml`, capped by the recipe's `host:` spec, or "
            "in a frozen recipe. Advance these by moving the pin or cap "
            "deliberately instead:"
        )
        out += [
            f"- `{r}` ({', '.join(d)}) — {p}" for p, r, d in pinned
        ]
        out.append("")
    return "\n".join(out)


def _match_precision(old: str, latest: str) -> str:
    """Truncate ``latest`` to ``old``'s component count for numeric prefix pins.

    Keeps major/minor ABI pins (``"12"`` → ``"13"``, ``"1.17"`` → ``"1.18"``)
    at their original precision instead of narrowing them to an exact patch
    release, while full versions (``"6.40.2"`` → ``"6.40.04"``) pass through.
    """
    if not re.fullmatch(r"\d+(?:\.\d+)*", old):
        return latest
    parts = latest.split(".")
    n = len(old.split("."))
    return ".".join(parts[:n]) if len(parts) > n else latest


def bump_affected_variants(variant_rows: list[tuple]) -> str:
    """Rewrite each behind variant pin in every recipe declaring it."""
    out = ["", "## Variant actions", ""]
    if not variant_rows:
        out.append("No variant pins behind conda-forge.")
        return "\n".join(out) + "\n"
    touched_recipes: set[Path] = set()
    for key, value, latest, recipes in variant_rows:
        target = _match_precision(value, latest)
        # Stage every rewrite before touching disk: a pin advanced in some
        # recipes but not others is worse than one left alone.
        staged = {}
        for recipe in recipes:
            variants = recipe.parent / "variants.yaml"
            text = rewrite_variant_pin(variants, key, value, target)
            if text is None:
                break
            staged[variants] = text
        if len(staged) != len(recipes):
            out.append(
                f"- `{key}`: **not rewritten** — could only update "
                f"{len(staged)}/{len(recipes)} recipes, and a partial lockstep "
                "bump would split the stack. Needs a look by hand."
            )
            continue
        for path, text in staged.items():
            path.write_text(text)
        touched_recipes.update(recipes)
        names = ", ".join(sorted(r.parent.name for r in recipes))
        out.append(f"- `{key}` {value} → {target} in {len(recipes)} recipe(s): {names}")

    bumped_recipes = []
    manual_recipes = []
    for recipe in sorted(touched_recipes):
        new = bump_build_number(recipe)
        if new is None:
            manual_recipes.append(recipe.parent.name)
        else:
            bumped_recipes.append(f"`{recipe.parent.name}` → build {new}")
    if bumped_recipes:
        out += ["", "Bumped `build.number` so rebuilt variants supersede old builds:"]
        out += [f"- {entry}" for entry in bumped_recipes]
    if manual_recipes:
        out += ["", "Needs manual `build.number` bump (no bumpable top-level `build.number`):"]
        out += [f"- `{name}`" for name in manual_recipes]
    out.append("")
    return "\n".join(out)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    # One or the other, never both: the two edit disjoint paths and land on
    # different branches (channel-drift vs variant-drift), and the report says
    # up front which half the run acts on — it cannot describe both at once.
    bump = ap.add_mutually_exclusive_group()
    bump.add_argument("--bump-recipes", action="store_true",
                      help="bump build.number once per affected recipe")
    bump.add_argument("--bump-variants", action="store_true",
                      help="rewrite variant pins conda-forge has moved past, in lockstep")
    ap.add_argument("--pr-body", type=Path, help="write the markdown report to this path")
    return ap


def main() -> int:
    args = build_parser().parse_args()

    views, failed = solver_views()
    if failed:
        print(
            f"error: could not fetch ship repodata for: {', '.join(failed)}; "
            "refusing to certify no-drift on partial data",
            file=sys.stderr,
        )
        return 2

    ship, dropped = drop_retired(merge_views(views), recipe_name_map())
    if dropped:
        print(f"note: no recipe builds {', '.join(dropped)}; checking only "
              "whether they shadow conda-forge", file=sys.stderr)
    shadowed, failed = detect_shadowed(views, dropped)
    if failed:
        print(
            f"error: could not list conda-forge builds of: {', '.join(failed)}; "
            "refusing to certify no-drift on partial data",
            file=sys.stderr,
        )
        return 2

    try:
        cf = conda_forge_versions(report_names(ship))
    except Exception as exc:  # noqa: BLE001 - transient / network / archive error
        print(
            f"error: could not fetch conda-forge versions/pinning: {exc}; "
            "refusing to certify no-drift on partial data",
            file=sys.stderr,
        )
        return 2
    rows = detect(ship, cf)
    pins, inconsistent = variant_pins()
    variant_rows = detect_variant_drift(pins, cf)
    global_variant_rows = detect_global_variant_drift(cf)

    scope = "recipes" if args.bump_recipes else "variants" if args.bump_variants else None
    report = render(
        rows, variant_rows, inconsistent, scope, shadowed, global_variant_rows
    )
    if rows and args.bump_recipes:
        report += bump_affected(rows)
    if args.bump_variants:
        report += bump_affected_variants(variant_rows)

    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        Path(summary).write_text(report, encoding="utf-8")
    if args.pr_body:
        args.pr_body.write_text(report, encoding="utf-8")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as fh:
            fh.write(f"shadowed={len(shadowed)}\n")

    if args.bump_recipes or args.bump_variants:
        return 0
    return 1 if (rows or variant_rows or inconsistent or shadowed or global_variant_rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
