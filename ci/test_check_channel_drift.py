#!/usr/bin/env python3
"""Regression tests for ci/check-channel-drift.py.

No pytest; run in the drift pixi env (the module imports ``rattler``):

    pixi run -e drift python ci/test_check_channel_drift.py
"""

import contextlib
import importlib.util
import io
import tarfile
import tempfile
import textwrap
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "check_channel_drift", Path(__file__).with_name("check-channel-drift.py")
)
drift = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drift)


class VersionOrderTest(unittest.TestCase):
    def assert_lt(self, a, b):
        self.assertEqual(drift.vcmp(a, b), -1, f"expected {a} < {b}")
        self.assertEqual(drift.vcmp(b, a), 1, f"expected {b} > {a}")

    def assert_eq(self, a, b):
        self.assertEqual(drift.vcmp(a, b), 0, f"expected {a} == {b}")

    def test_dev_sorts_below_release(self):
        # dev-releases precede the corresponding final release
        self.assert_lt("1.0.dev1", "1.0")
        self.assert_lt("1.0dev1", "1.0")
        self.assert_lt("2.3.4.dev0", "2.3.4")

    def test_dev_sorts_below_other_prereleases(self):
        # conda upper-cases "dev" so it sorts below alpha/beta/rc markers
        self.assert_lt("1.0dev1", "1.0a1")
        self.assert_lt("1.0.dev1", "1.0.rc1")

    def test_post_sorts_above_release(self):
        # post-releases follow the corresponding final release ...
        self.assert_lt("1.0", "1.0.post1")
        self.assert_lt("1.0", "1.0post1")
        # ... but still precede the next micro release. (A hand-rolled
        # "post == infinity" comparator got this wrong; rattler is authoritative.)
        self.assert_lt("1.0.post1", "1.0.1")

    def test_ordering_chain(self):
        for a, b in zip(
            ["1.0dev1", "1.0a1", "1.0rc1", "1.0", "1.0.post1"],
            ["1.0a1", "1.0rc1", "1.0", "1.0.post1", "1.1"],
        ):
            self.assert_lt(a, b)

    def test_basic_and_equivalence(self):
        self.assert_eq("1.0", "1.0.0")
        self.assert_lt("1.9", "1.10")
        self.assert_lt("1.0", "2.0")

    def test_exceeds_uses_conda_semantics(self):
        # a conda-forge post-release must trip a "< final" upper bound
        self.assertTrue(drift.exceeds("1.0.post1", "<", "1.0"))
        # a dev-release must NOT trip it
        self.assertFalse(drift.exceeds("1.0.dev1", "<", "1.0"))

    def test_stale_constraint_handles_exact_and_wildcard_pins(self):
        self.assertTrue(drift.stale_constraint("==5.0.1", "5.0.2"))
        self.assertFalse(drift.stale_constraint("==5.0.1", "5.0.1"))
        self.assertFalse(drift.stale_constraint("==5.0.1", "5.0.0"))
        self.assertTrue(drift.stale_constraint("11.5.0.*", "11.5.1"))
        self.assertFalse(drift.stale_constraint("11.5.0.*", "11.5.0"))
        self.assertFalse(drift.stale_constraint(">=2.7", "2.8"))
        self.assertFalse(drift.stale_constraint(">=2.7", "2.6"))
        self.assertTrue(drift.stale_constraint(">=2.7,<2.8.0a0", "2.8"))
        self.assertTrue(drift.stale_constraint("1.2|1.3", "1.4"))
        self.assertFalse(drift.stale_constraint("1.2|1.4", "1.4"))


def fake_repodata(per_subdir):
    """Patch drift.fetch_json to serve (or raise) a payload per subdir."""

    def fake_fetch(url):
        for subdir, payload in per_subdir.items():
            if subdir in url:
                if isinstance(payload, Exception):
                    raise payload
                return payload
        raise AssertionError(f"unexpected url {url}")

    return mock.patch.object(drift, "fetch_json", side_effect=fake_fetch)


class SelectionTest(unittest.TestCase):
    def _fake_repodata(self, per_subdir):
        patcher = fake_repodata(per_subdir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_retains_tied_build_variants(self):
        # two builds tied on version + build_number but with distinct build
        # strings must both be retained for inspection
        pkg = lambda build, deps: {  # noqa: E731
            "name": "foo", "version": "1.0", "build_number": 0,
            "build": build, "depends": deps,
        }
        self._fake_repodata({
            "linux-64": {"packages": {
                "foo-a.tar.bz2": pkg("cxx20_h0_0", ["bar <2"]),
                "foo-b.tar.bz2": pkg("cxx23_h1_0", ["bar <3"]),
            }},
            "linux-aarch64": {"packages": {}},
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {}},
        })
        picked, failed = drift.latest_builds()
        self.assertEqual(failed, [])
        self.assertEqual(len(picked["foo"]), 2)
        rows = drift.detect(picked, {"bar": "2.5"})
        # the <2 variant drifts against bar 2.5; the <3 one does not
        drifted = {(r[0], r[3]) for r in rows}
        self.assertIn(("foo", "<2"), drifted)
        self.assertNotIn(("foo", "<3"), drifted)

    def test_higher_supersedes_ties(self):
        pkg = lambda ver, bn, build: {  # noqa: E731
            "name": "foo", "version": ver, "build_number": bn,
            "build": build, "depends": [],
        }
        self._fake_repodata({
            "linux-64": {"packages": {
                "a": pkg("1.0", 0, "h0_0"),
                "b": pkg("1.0", 0, "h1_0"),
                "c": pkg("1.1", 0, "h0_0"),  # strictly higher wipes the ties
            }},
            "linux-aarch64": {"packages": {}},
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {}},
        })
        picked, _ = drift.latest_builds()
        self.assertEqual([r["version"] for r in picked["foo"]], ["1.1"])

    def test_aarch64_builds_are_inspected(self):
        # the same recipe built for linux-64 and linux-aarch64 ties on
        # version + build_number; a stale pin on either platform must surface
        pkg = lambda build, deps: {  # noqa: E731
            "name": "foo", "version": "1.0", "build_number": 0,
            "build": build, "depends": deps,
        }
        self._fake_repodata({
            "linux-64": {"packages": {"a": pkg("h0_0", ["bar <3"])}},
            "linux-aarch64": {"packages": {"b": pkg("h1_0", ["bar <2"])}},
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {}},
        })
        picked, failed = drift.latest_builds()
        self.assertEqual(failed, [])
        rows = drift.detect(picked, {"bar": "2.5"})
        self.assertEqual({(r[0], r[3]) for r in rows}, {("foo", "<2")})

    def test_newer_aarch64_build_does_not_hide_linux64(self):
        # aarch64 being a version ahead must not drop the linux-64 build,
        # whose stale pin still has to surface
        pkg = lambda ver, deps: {  # noqa: E731
            "name": "foo", "version": ver, "build_number": 0,
            "build": "h0_0", "depends": deps,
        }
        self._fake_repodata({
            "linux-64": {"packages": {"a": pkg("1.0", ["bar <2"])}},
            "linux-aarch64": {"packages": {"b": pkg("1.1", ["bar <3"])}},
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {}},
        })
        picked, _ = drift.latest_builds()
        self.assertEqual(sorted(r["version"] for r in picked["foo"]), ["1.0", "1.1"])
        rows = drift.detect(picked, {"bar": "2.5"})
        self.assertEqual({(r[1]["version"], r[3]) for r in rows}, {("1.0", "<2")})

    @staticmethod
    def _http_error(code):
        return urllib.error.HTTPError("https://prefix.dev", code, "x", {}, None)

    def test_missing_optional_subdirs_count_as_empty(self):
        # prefix.dev answers 404 for a subdir until its first upload
        self._fake_repodata({
            "linux-64": {"packages": {}},
            "linux-aarch64": self._http_error(404),
            "osx-arm64": self._http_error(404),
            "noarch": {"packages": {}},
        })
        with contextlib.redirect_stderr(io.StringIO()):
            _picked, failed = drift.latest_builds()
        self.assertEqual(failed, [])

    def test_other_fetch_errors_still_fail(self):
        # only a 404 on an optional subdir is forgiven
        self._fake_repodata({
            "linux-64": self._http_error(404),
            "linux-aarch64": self._http_error(503),
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {}},
        })
        with contextlib.redirect_stderr(io.StringIO()):
            _picked, failed = drift.latest_builds()
        self.assertEqual(failed, ["linux-64", "linux-aarch64"])

    def test_lagging_platform_is_selected_per_view(self):
        # linux-64 has moved on to build 1 while linux-aarch64 is still on
        # build 0; each platform's solver still picks its own latest, so the
        # stale aarch64 pin must not be hidden by the newer linux-64 build
        pkg = lambda bn, build, deps: {  # noqa: E731
            "name": "foo", "version": "1.0", "build_number": bn,
            "build": build, "depends": deps,
        }
        self._fake_repodata({
            "linux-64": {"packages": {"a": pkg(1, "h0_1", ["bar <3"])}},
            "linux-aarch64": {"packages": {"b": pkg(0, "h1_0", ["bar <2"])}},
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {}},
        })
        picked, _ = drift.latest_builds()
        self.assertEqual(sorted(r["build"] for r in picked["foo"]), ["h0_1", "h1_0"])
        rows = drift.detect(picked, {"bar": "2.5"})
        self.assertEqual({(r[0], r[3]) for r in rows}, {("foo", "<2")})

    def test_noarch_record_shared_by_views_is_kept_once(self):
        rec = {
            "name": "baz", "version": "1.0", "build_number": 0,
            "build": "pyh0_0", "depends": ["bar <2"],
        }
        self._fake_repodata({
            "linux-64": {"packages": {}},
            "linux-aarch64": {"packages": {}},
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {"baz": rec}},
        })
        picked, _ = drift.latest_builds()
        self.assertEqual(picked["baz"], [rec])
        self.assertEqual(len(drift.detect(picked, {"bar": "2.5"})), 1)

    def test_fetch_failure_is_reported(self):
        self._fake_repodata({
            "linux-64": RuntimeError("boom"),
            "linux-aarch64": {"packages": {}},
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {}},
        })
        _picked, failed = drift.latest_builds()
        self.assertEqual(failed, ["linux-64"])

    def test_ignored_dep_names_are_skipped(self):
        # eigen-abi and root_cxx_standard are ABI/variant markers (IGNORE_DEPS):
        # higher conda-forge values must not be flagged, while genuine drift is.
        rec = {
            "name": "shipgeometry", "version": "0.2.1", "build_number": 3,
            "build": "hb0f4dca_3",
            "depends": ["eigen-abi >=5.0.1.80,<5.0.1.81.0a0",
                        "root_cxx_standard ==20",
                        "libboost >=1.90.0,<1.91.0a0"],
        }
        rows = drift.detect(
            {"shipgeometry": [rec]},
            {"eigen-abi": "5.0.1.100", "root_cxx_standard": "23", "libboost": "1.91.0"},
        )
        flagged = {r[2] for r in rows}
        self.assertNotIn("eigen-abi", flagged)
        self.assertNotIn("root_cxx_standard", flagged)
        self.assertIn("libboost", flagged)


def cf_file(name, version, build_number, subdir):
    return {"name": name, "version": version, "build_number": build_number,
            "build": f"hcf_{build_number}", "subdir": subdir}


def ship_rec(name, version, build_number):
    return {"name": name, "version": version, "build_number": build_number,
            "build": f"hship_{build_number}"}


class ShadowTest(unittest.TestCase):
    """No-recipe channel packages that hide a newer conda-forge build."""

    def shadowed(self, views, files):
        with contextlib.redirect_stderr(io.StringIO()):
            return drift.detect_shadowed(views, sorted(files), files.get)

    def test_same_version_rebuild_is_shadowed(self):
        # Regression: libjsonnet 0.22.0 _1 on the ship channel hid
        # conda-forge's 0.22.0 _2 on linux-64.
        rows, failed = self.shadowed(
            {"linux-64": {"libjsonnet": [ship_rec("libjsonnet", "0.22.0", 1)]}},
            {"libjsonnet": [cf_file("libjsonnet", "0.22.0", 1, "linux-64"),
                            cf_file("libjsonnet", "0.22.0", 2, "linux-64")]},
        )
        self.assertEqual(failed, [])
        self.assertEqual([(r[0], r[1], r[3]["build"]) for r in rows],
                         [("libjsonnet", "linux-64", "hcf_2")])

    def test_newer_version_is_shadowed(self):
        rows, _ = self.shadowed(
            {"linux-64": {"foo": [ship_rec("foo", "1.0", 5)]}},
            {"foo": [cf_file("foo", "1.1", 0, "linux-64")]},
        )
        self.assertEqual(len(rows), 1)

    def test_equal_or_older_conda_forge_build_is_not_shadowed(self):
        rows, _ = self.shadowed(
            {"linux-64": {"foo": [ship_rec("foo", "1.0", 1)]}},
            {"foo": [cf_file("foo", "1.0", 1, "linux-64"),
                     cf_file("foo", "0.9", 7, "linux-64")]},
        )
        self.assertEqual(rows, [])

    def test_only_the_same_platform_counts(self):
        # A newer linux-64 build says nothing about our aarch64 one.
        rows, _ = self.shadowed(
            {"linux-aarch64": {"foo": [ship_rec("foo", "1.0", 0)]}},
            {"foo": [cf_file("foo", "2.0", 0, "linux-64")]},
        )
        self.assertEqual(rows, [])

    def test_noarch_conda_forge_build_counts_for_every_platform(self):
        rows, _ = self.shadowed(
            {"linux-64": {"foo": [ship_rec("foo", "1.0", 0)]},
             "linux-aarch64": {"foo": [ship_rec("foo", "1.0", 0)]}},
            {"foo": [cf_file("foo", "1.1", 0, "noarch")]},
        )
        self.assertEqual(sorted(r[1] for r in rows), ["linux-64", "linux-aarch64"])

    def test_noarch_build_replaced_on_one_platform_is_kept(self):
        # Our noarch build is the pick on every platform, but conda-forge
        # only has a newer build for osx-arm64: deleting ours from noarch
        # would leave Linux without the package.
        rec = {**ship_rec("foo", "1.0", 0), "subdir": "noarch"}
        rows, _ = self.shadowed(
            {"linux-64": {"foo": [rec]}, "osx-arm64": {"foo": [rec]}},
            {"foo": [cf_file("foo", "2.0", 0, "osx-arm64")]},
        )
        self.assertEqual([(r[1], r[2].get("keep_on")) for r in rows],
                         [("osx-arm64", ["linux-64"])])
        report = drift.render([], [], {}, shadowed=rows)
        self.assertIn("(noarch; *keep*: still needed on linux-64)", report)

    def test_noarch_build_replaced_everywhere_is_not_kept(self):
        rec = {**ship_rec("foo", "1.0", 0), "subdir": "noarch"}
        rows, _ = self.shadowed(
            {"linux-64": {"foo": [rec]}, "osx-arm64": {"foo": [rec]}},
            {"foo": [cf_file("foo", "2.0", 0, "noarch")]},
        )
        self.assertEqual([r[2].get("keep_on") for r in rows], [None, None])

    def test_package_missing_from_conda_forge_is_skipped(self):
        rows, failed = self.shadowed(
            {"linux-64": {"acts-ship": [ship_rec("acts-ship", "1.0", 0)]}},
            {"acts-ship": None},
        )
        self.assertEqual((rows, failed), ([], []))

    def test_listing_failure_is_reported(self):
        def boom(_name):
            raise OSError("boom")

        with contextlib.redirect_stderr(io.StringIO()):
            rows, failed = drift.detect_shadowed(
                {"linux-64": {"foo": [ship_rec("foo", "1.0", 0)]}}, ["foo"], boom)
        self.assertEqual((rows, failed), ([], ["foo"]))

    def test_report_lists_shadowed_package(self):
        rows, _ = self.shadowed(
            {"linux-64": {"libjsonnet": [ship_rec("libjsonnet", "0.22.0", 1)]}},
            {"libjsonnet": [cf_file("libjsonnet", "0.22.0", 2, "linux-64")]},
        )
        report = drift.render([], [], {}, shadowed=rows)
        self.assertIn("## Shadowing conda-forge", report)
        self.assertIn("| libjsonnet | linux-64 | 0.22.0 `hship_1` (linux-64) "
                      "| 0.22.0 `hcf_2` |", report)

    def test_report_names_noarch_storage_for_noarch_builds(self):
        # A noarch ship build shadows per platform, but lives in noarch.
        ours = {**ship_rec("foo", "1.0", 0), "subdir": "noarch"}
        rows, _ = self.shadowed(
            {"linux-64": {"foo": [ours]}},
            {"foo": [cf_file("foo", "1.1", 0, "linux-64")]},
        )
        report = drift.render([], [], {}, shadowed=rows)
        self.assertIn("| foo | linux-64 | 1.0 `hship_0` (noarch) |", report)

    def test_solver_views_tag_records_with_their_subdir(self):
        rec = lambda: {"name": "foo", "version": "1.0",  # noqa: E731
                       "build_number": 0, "build": "h0"}
        with fake_repodata({
            "linux-64": {"packages": {}},
            "linux-aarch64": urllib.error.HTTPError("u", 404, "nf", {}, None),
            "osx-arm64": {"packages": {}},
            "noarch": {"packages": {"foo.tar.bz2": rec()}},
        }), contextlib.redirect_stderr(io.StringIO()):
            views, failed = drift.solver_views()
        self.assertEqual(failed, [])
        # The missing aarch64 subdir still gets a view holding noarch packages.
        self.assertEqual(sorted(views), ["linux-64", "linux-aarch64", "osx-arm64"])
        self.assertEqual(views["linux-aarch64"]["foo"][0]["subdir"], "noarch")

    def test_conda_forge_files_maps_404_to_none(self):
        err = urllib.error.HTTPError("u", 404, "nf", {}, None)
        with mock.patch.object(drift, "fetch_json", side_effect=err):
            self.assertIsNone(drift.conda_forge_files("acts-ship"))

    def test_conda_forge_files_keeps_only_served_builds(self):
        def entry(build, labels):
            return {"version": "0.22.0", "labels": labels, "attrs": {
                "subdir": "linux-64", "build": build, "build_number": 2}}

        payload = {"files": [
            entry("h4dbf13b_2", ["main"]),
            entry("hbroken_2", ["main", "broken"]),
            entry("hdev_2", ["dev"]),
        ]}
        with mock.patch.object(drift, "fetch_json", return_value=payload):
            self.assertEqual(drift.conda_forge_files("libjsonnet"), [{
                "name": "libjsonnet", "version": "0.22.0", "build": "h4dbf13b_2",
                "build_number": 2, "subdir": "linux-64"}])


class _TempRecipes(unittest.TestCase):
    """Base: point RECIPES_DIR and GLOBAL_VARIANTS at a throwaway tree."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.recipes = Path(self._tmp.name)
        self._orig_dir = drift.RECIPES_DIR
        self._orig_global = drift.GLOBAL_VARIANTS
        drift.RECIPES_DIR = self.recipes
        drift.GLOBAL_VARIANTS = self.recipes / "global-variants.yaml"
        drift.variant_pinned_deps.cache_clear()
        drift._recipe_host_specs.cache_clear()
        self.addCleanup(self._restore)

    def _restore(self):
        drift.RECIPES_DIR = self._orig_dir
        drift.GLOBAL_VARIANTS = self._orig_global
        drift.variant_pinned_deps.cache_clear()
        drift._recipe_host_specs.cache_clear()
        self._tmp.cleanup()

    def write(self, dirname, recipe: str, variants: str | None = None) -> Path:
        d = self.recipes / dirname
        d.mkdir()
        (d / "recipe.yaml").write_text(textwrap.dedent(recipe).lstrip())
        if variants is not None:
            (d / "variants.yaml").write_text(textwrap.dedent(variants).lstrip())
        return d / "recipe.yaml"

    def write_global(self, content: str) -> Path:
        drift.GLOBAL_VARIANTS.write_text(textwrap.dedent(content).lstrip())
        drift.variant_pinned_deps.cache_clear()
        drift._recipe_host_specs.cache_clear()
        return drift.GLOBAL_VARIANTS

    @staticmethod
    def row(pkg, dep):
        rec = {"name": pkg, "version": "0.1.0", "build_number": 2, "build": "h0_2"}
        return (pkg, rec, dep, ">=1,<2", "3.0")


MULTI_OUTPUT = """
    build:
      number: 2

    outputs:
      - package:
          name: thing-core
        build:
          files:
            - lib/libthing.so
      - package:
          name: thing-tools
        build:
          files:
            - bin/thing
"""

ROOT_PIN = """
    root_cxx_standard:
      - "20"
      - "23"
    root_base:
      - "6.40.2"
"""


class RecipeBumpTest(_TempRecipes):
    """build.number bumping, incl. multi-output and repeated-output recipes."""

    def test_multi_output_top_level_number_is_bumped(self):
        # Nested output build: blocks are indented, so only the column-0 one —
        # which governs every output — is touched.
        recipe = self.write("thing", MULTI_OUTPUT)
        self.assertEqual(drift.bump_build_number(recipe), 3)
        text = recipe.read_text()
        self.assertIn("build:\n  number: 3\n", text)
        self.assertEqual(text.count("number:"), 1)

    def test_build_number_with_inline_comment_is_bumped(self):
        recipe = self.write("commented", """
            package:
              name: commented
            build:
              number: 4  # keep comment
        """)
        self.assertEqual(drift.bump_build_number(recipe), 5)
        self.assertIn("  number: 5  # keep comment\n", recipe.read_text())

    def test_recipe_name_map_ignores_recipe_and_staging_names(self):
        self.write("split", """
            recipe:
              name: split-wrapper
            outputs:
              - staging:
                  name: split-build
              - package:
                  name: split-core
        """)
        mapping = drift.recipe_name_map()
        self.assertEqual(list(mapping), ["split-core"])

    def test_templated_number_is_left_for_manual_handling(self):
        self.write("tmpl", """
            context:
              build_number: 0

            build:
              number: ${{ build_number }}

            outputs:
              - package:
                  name: tmpl-core
        """)
        self.assertIsNone(drift.bump_build_number(self.recipes / "tmpl" / "recipe.yaml"))
        report = drift.bump_affected([self.row("tmpl-core", "libboost")])
        self.assertIn("no bumpable top-level", report)
        self.assertIn("`tmpl`", report)

    def test_recipe_bumped_once_when_several_outputs_flagged(self):
        # Regression: both outputs map to one recipe.yaml, so iterating package
        # names rather than recipes bumped it twice.
        recipe = self.write("thing", MULTI_OUTPUT)
        drift.bump_affected([
            self.row("thing-core", "libboost"),
            self.row("thing-tools", "gsl"),
        ])
        self.assertIn("build:\n  number: 3\n", recipe.read_text())

    def test_package_without_recipe_is_dropped(self):
        # Regression: acts-ship builds outlived its recipe and kept being
        # reported as drift that no rebuild here could fix.
        self.write("thing", MULTI_OUTPUT)
        ship = {"thing-core": [{}], "acts-ship": [{}], "libjsonnet": [{}]}
        kept, dropped = drift.drop_retired(ship, drift.recipe_name_map())
        self.assertEqual(list(kept), ["thing-core"])
        self.assertEqual(dropped, ["acts-ship", "libjsonnet"])


class VariantPinTest(_TempRecipes):
    """Deps pinned by our own variants.yaml, and pins that fall behind."""

    def simple(self, dirname, variants=None, number=2):
        return self.write(
            dirname,
            f"package:\n  name: {dirname}\n\nbuild:\n  number: {number}\n",
            variants,
        )

    def test_matrix_keys_are_not_pins(self):
        self.simple("alpha", ROOT_PIN)
        pins, inconsistent = drift.variant_pins()
        # root_cxx_standard carries two values: a build matrix, not a pin.
        self.assertEqual(sorted(pins), ["root_base"])
        self.assertEqual(pins["root_base"][0], "6.40.2")
        self.assertEqual(inconsistent, {})

    def test_divergent_values_reported_as_inconsistent(self):
        self.simple("alpha", ROOT_PIN)
        self.simple("beta", 'root_base:\n  - "6.40.04"\n')
        pins, inconsistent = drift.variant_pins()
        self.assertNotIn("root_base", pins)
        self.assertEqual(sorted(inconsistent["root_base"]), ["6.40.04", "6.40.2"])

    def test_variant_pinned_dep_does_not_trigger_a_bump(self):
        recipe = self.simple("alpha", ROOT_PIN)
        report = drift.bump_affected([self.row("alpha", "root_base")])
        self.assertIn("  number: 2\n", recipe.read_text())
        self.assertIn("variants.yaml", report)
        self.assertIn("root_base", report)

    def test_unpinned_dep_still_triggers_a_bump(self):
        # Same recipe, also flagged for something its variants.yaml does not pin.
        recipe = self.simple("alpha", ROOT_PIN)
        drift.bump_affected([
            self.row("alpha", "root_base"),
            self.row("alpha", "gsl"),
        ])
        self.assertIn("  number: 3\n", recipe.read_text())

    def test_recipe_pinning_only_a_matrix_key_is_bumpable(self):
        # rootegpythia6 pins only root_cxx_standard, so its root_base pin does
        # refresh on a rebuild and the bump is worth making.
        recipe = self.simple("gamma", 'root_cxx_standard:\n  - "20"\n  - "23"\n')
        drift.bump_affected([self.row("gamma", "root_base")])
        self.assertIn("  number: 3\n", recipe.read_text())

    def test_matrix_over_a_real_dependency_still_flags_drift(self):
        # A multi-valued key is a build matrix even when it names a package:
        # a rebuild does refresh that dependency's pin, so it is bumped.
        recipe = self.simple("delta", 'python:\n  - "3.12"\n  - "3.13"\n')
        self.assertEqual(drift.variant_pinned_deps(recipe), frozenset())
        drift.bump_affected([self.row("delta", "python")])
        self.assertIn("  number: 3\n", recipe.read_text())

    def test_split_rows_partitions_on_the_owning_recipe(self):
        self.simple("alpha", ROOT_PIN)
        stale, pinned, *_ = drift.split_rows([
            self.row("alpha", "root_base"),
            self.row("alpha", "gsl"),
        ])
        self.assertEqual([r[2] for r in stale], ["gsl"])
        self.assertEqual([r[2] for r in pinned], ["root_base"])

    def test_detect_variant_drift(self):
        self.simple("alpha", ROOT_PIN)
        pins, _ = drift.variant_pins()
        rows = drift.detect_variant_drift(pins, {"root_base": "6.40.04"})
        self.assertEqual([(r[0], r[1], r[2]) for r in rows],
                         [("root_base", "6.40.2", "6.40.04")])
        # Level pegging, and keys conda-forge does not know, yield nothing.
        self.assertEqual(drift.detect_variant_drift(pins, {"root_base": "6.40.2"}), [])
        self.assertEqual(drift.detect_variant_drift(pins, {}), [])

    def test_devel_pin_holds_the_runtime_dependency(self):
        # fairroot pins libboost-devel, but its build depends on libboost (the
        # run_export), so that is the dependency a rebuild would not refresh.
        recipe = self.simple("fairroot", 'libboost-devel:\n  - "1.90"\n')
        self.assertIn("libboost", drift.variant_pinned_deps(recipe))
        stale, pinned, *_ = drift.split_rows([self.row("fairroot", "libboost")])
        self.assertEqual((stale, [r[2] for r in pinned]), ([], ["libboost"]))

    def test_ignored_variant_drift_key_is_skipped(self):
        self.simple("fairroot", 'libboost-devel:\n  - "1.90"\n')
        pins, _ = drift.variant_pins()
        with mock.patch.object(drift, "IGNORE_VARIANT_DRIFT", {"libboost-devel"}):
            self.assertEqual(
                drift.detect_variant_drift(pins, {"libboost-devel": "1.92.0"}), [])

    def test_pin_with_build_selector_is_not_variant_drift(self):
        self.simple("phlex", "python:\n  - 3.14.* *_cp314\n")
        pins, _ = drift.variant_pins()
        self.assertEqual(pins["python"][0], "3.14.* *_cp314")
        self.assertEqual(drift.detect_variant_drift(pins, {"python": "3.15.2"}), [])

    def test_matchspec_and_prefix_variant_pins_do_not_crash_or_false_drift(self):
        # Regression: recipes/phlex/variants.yaml carries a python build-string
        # selector (3.14.* *_cp314) and prefix pins (fmt "12", spdlog "1.17",
        # numpy "2"). None of those should crash Version() or flag minor/patch
        # updates within the pinned prefix.
        self.simple("phlex", """
            python:
              - 3.14.* *_cp314
            numpy:
              - "2"
            spdlog:
              - "1.17"
            fmt:
              - "12"
        """)
        pins, _ = drift.variant_pins()
        rows = drift.detect_variant_drift(
            pins,
            {
                "python": "3.15.0",
                "numpy": "2.4.1",
                "spdlog": "1.17.1",
                "fmt": "12.1.0",
            },
        )
        self.assertEqual(rows, [])
        # A genuine major bump past the prefix still surfaces, and rewriting
        # preserves the prefix precision ("12" -> "13", not "13.0.0").
        rows = drift.detect_variant_drift(pins, {"fmt": "13.0.0", "spdlog": "1.18.2"})
        self.assertEqual(
            [(r[0], r[1], r[2]) for r in rows],
            [("fmt", "12", "13.0.0"), ("spdlog", "1.17", "1.18.2")],
        )
        report = drift.bump_affected_variants(rows)
        self.assertIn("`fmt` 12 → 13", report)
        self.assertIn("`spdlog` 1.17 → 1.18", report)
        phlex_variants = (self.recipes / "phlex" / "variants.yaml").read_text()
        self.assertIn('  - "13"\n', phlex_variants)
        self.assertIn('  - "1.18"\n', phlex_variants)
        # Pinning python also holds python_abi so a rebuild isn't triggered.
        phlex_recipe = self.recipes / "phlex" / "recipe.yaml"
        self.assertIn("python_abi", drift.variant_pinned_deps(phlex_recipe))

    def test_global_variants_pin_prevents_recipe_bump(self):
        # Regression: geant4 is pinned in global-variants.yaml rather than each
        # recipe's variants.yaml. A newer conda-forge geant4 must not trigger
        # an infinite build.number bump loop.
        self.write_global("""
            c_compiler_version:
              - if: linux
                then: "15"
              - if: osx
                then: "20"
            geant4:
              - "11.5.0"
        """)
        recipe = self.simple("aegir")
        self.assertIn("geant4", drift.variant_pinned_deps(recipe))
        stale, pinned, *_ = drift.split_rows([self.row("aegir", "geant4")])
        self.assertEqual((stale, [r[2] for r in pinned]), ([], ["geant4"]))
        drift.bump_affected([self.row("aegir", "geant4")])
        self.assertIn("  number: 2\n", recipe.read_text())

    def test_global_pin_holds_only_where_it_reaches(self):
        # root_base is pinned globally. fairroot lists it bare, so the variant
        # applies and a rebuild reproduces the pin. trout constrains it
        # (root_base >=6.42), so its rebuild solves freely and refreshes it.
        self.write_global("""
            c_compiler_version:
              - "15"
            root_base:
              - "6.42.02"
        """)
        fairroot = self.host("fairroot", "root_base", "root_cxx_standard")
        trout = self.host("trout", "root_base >=6.42", "root_cxx_standard ==23")
        self.assertIn("root_base", drift.variant_pinned_deps(fairroot))
        self.assertNotIn("root_base", drift.variant_pinned_deps(trout))
        # A key the recipe doesn't name (a compiler) still applies.
        self.assertIn("c_compiler_version", drift.variant_pinned_deps(trout))
        stale, pinned, *_ = drift.split_rows([
            self.cf_row("fairroot", "root_base", ">=6.42.2,<6.42.3.0a0", "6.42.04"),
            self.cf_row("trout", "root_base", ">=6.42.2,<6.42.3.0a0", "6.42.04"),
        ])
        self.assertEqual([r[0] for r in stale], ["trout"])
        self.assertEqual([r[0] for r in pinned], ["fairroot"])

    def test_global_pin_held_if_any_output_lists_it_bare(self):
        # Multi-output recipes pool their outputs' host: blocks; one bare
        # entry is enough for the variant to apply. The control constrains
        # root_base in every output, so it is only right if the outputs are
        # read: skipping them would leave the key unnamed and count it held.
        self.write_global('root_base:\n  - "6.42.02"\n')
        outputs = """
            build:
              number: 2

            outputs:
              - package:
                  name: {name}-core
                requirements:
                  host:
                    - root_base >=6.42
              - package:
                  name: {name}-io
                requirements:
                  host:
                    - {second}
        """
        mixed = self.write("mixed", outputs.format(name="mixed", second="root_base"))
        constrained = self.write(
            "constrained", outputs.format(name="constrained", second="root_base >=6.42"))
        self.assertIn("root_base", drift.variant_pinned_deps(mixed))
        self.assertNotIn("root_base", drift.variant_pinned_deps(constrained))

    def host(self, dirname, *specs, number=2):
        body = "".join(f"    - {s}\n" for s in specs)
        return self.write(
            dirname,
            f"package:\n  name: {dirname}\n\nbuild:\n  number: {number}\n\n"
            f"requirements:\n  host:\n{body}",
        )

    @staticmethod
    def cf_row(pkg, dep, constraint, target):
        rec = {"name": pkg, "version": "0.1.0", "build_number": 2, "build": "h0_2"}
        return (pkg, rec, dep, constraint, target)

    def test_recipe_host_cap_holds_the_pin(self):
        # Regression (#332): trout caps phlex below 0.5 and fairship caps
        # acts-core at 48.*, so a rebuild reproduces the old pins.
        trout = self.host("trout", "phlex >=0.4.1,<0.5")
        fairship = self.host("fairship", "acts-core 48.*")
        rows = [
            self.cf_row("trout", "phlex", ">=0.4.3,<0.5.0a0", "0.5.0"),
            self.cf_row("fairship", "acts-core", ">=48.5.0,<48.5.1.0a0", "49.1.0"),
        ]
        stale, pinned, capped, frozen = drift.split_rows(rows)
        self.assertEqual((stale, pinned, frozen), ([], [], []))
        self.assertEqual([r[2] for r in capped], ["phlex", "acts-core"])
        report = drift.bump_affected(rows)
        self.assertIn("  number: 2\n", trout.read_text())
        self.assertIn("  number: 2\n", fairship.read_text())
        self.assertIn("`trout` (phlex)", report)
        self.assertIn("## Pins capped by our own recipes", drift.render(rows, [], {}))

    def test_cap_within_reach_does_not_hold(self):
        # A lower bound only, or a cap the target satisfies, lets a rebuild
        # move on, so the pin is stale.
        recipe = self.host("shannon", "phlex >=0.4.1", "fmt <13")
        rows = [
            self.cf_row("shannon", "phlex", ">=0.4.3,<0.5.0a0", "0.5.0"),
            self.cf_row("shannon", "fmt", ">=12.1.0,<12.2.0a0", "12.2.1"),
        ]
        stale, *_ = drift.split_rows(rows)
        self.assertEqual([r[2] for r in stale], ["phlex", "fmt"])
        drift.bump_affected(rows)
        self.assertIn("  number: 3\n", recipe.read_text())

    def test_devel_host_cap_holds_the_runtime_pin(self):
        self.host("fairroot", "libboost-devel 1.90.*")
        _, _, capped, _ = drift.split_rows(
            [self.cf_row("fairroot", "libboost", ">=1.90.0,<1.91.0a0", "1.93.0")])
        self.assertEqual([r[2] for r in capped], ["libboost"])

    def test_devel_host_cap_without_variant_mapping_holds(self):
        # tbb-devel is not in VARIANT_RUN_NAMES, but its cap still keeps the
        # tbb run_export where it is.
        recipe = self.host("sim", "tbb-devel <2023")
        rows = [self.cf_row("sim", "tbb", ">=2022.3,<2023.0a0", "2023.1.0")]
        _, _, capped, _ = drift.split_rows(rows)
        self.assertEqual([r[2] for r in capped], ["tbb"])
        drift.bump_affected(rows)
        self.assertIn("  number: 2\n", recipe.read_text())

    def test_report_names_cover_depends_and_variant_keys(self):
        self.simple("fairroot", 'libboost-devel:\n  - "1.90"\n')
        self.write_global('geant4:\n  - "11.5.0"\n')
        ship = {"fairroot": [{"depends": ["gsl >=2.8,<2.9.0a0", "vmc"]}]}
        names = drift.report_names(ship)
        self.assertLessEqual(
            {"gsl", "vmc", "libboost-devel", "libboost", "geant4"}, names)
        self.assertNotIn("gaudi", names)

    def test_frozen_recipe_is_never_bumped(self):
        # Regression (#332): aegir-genie 0.4.0 can no longer solve, so its
        # root_base drift is real but a rebuild cannot fix it.
        recipe = self.host("aegir-genie", "root_base >=6.42")
        rows = [self.cf_row("aegir-genie", "root_base", ">=6.42.0,<6.42.1.0a0", "6.42.02")]
        with mock.patch.object(drift, "FROZEN_RECIPES", {"aegir-genie": "cannot solve"}):
            stale, pinned, capped, frozen = drift.split_rows(rows)
            self.assertEqual((stale, pinned, capped), ([], [], []))
            self.assertEqual(len(frozen), 1)
            report = drift.render(rows, [], {})
            drift.bump_affected(rows)
        self.assertIn("## Frozen recipes", report)
        self.assertIn("- `aegir-genie`: cannot solve", report)
        self.assertIn("  number: 2\n", recipe.read_text())

    def test_variant_held_at_conda_forge_pinning_is_not_drift(self):
        # Regression (#331): vmc 2.3 is released, but conda-forge's pinning is
        # still 2.2, so the effective target matches our pin.
        self.simple("geant3", 'vmc:\n  - "2.2"\n')
        pins, _ = drift.variant_pins()
        cf = drift.apply_pinning({"vmc": "2.3"}, {"vmc": "2.2"})
        self.assertEqual(drift.detect_variant_drift(pins, cf), [])
        self.assertEqual(len(drift.detect_variant_drift(pins, {"vmc": "2.3"})), 1)

    def test_bump_variants_rewrites_every_recipe_and_keeps_quoting(self):
        a = self.simple("alpha", ROOT_PIN)
        b = self.simple("beta", ROOT_PIN)
        pins, _ = drift.variant_pins()
        rows = drift.detect_variant_drift(pins, {"root_base": "6.40.04"})
        drift.bump_affected_variants(rows)
        for recipe in (a, b):
            text = (recipe.parent / "variants.yaml").read_text()
            self.assertIn('root_base:\n  - "6.40.04"\n', text)
            self.assertIn('  - "20"\n  - "23"\n', text)  # matrix untouched
            # build.number is also bumped so new variants supersede old ones.
            self.assertIn("  number: 3\n", recipe.read_text())

    def test_bump_variants_bumps_recipe_number_once_for_multiple_keys(self):
        recipe = self.simple("phlex", 'fmt:\n  - "12"\nspdlog:\n  - "1.17"\n', number=1)
        pins, _ = drift.variant_pins()
        rows = drift.detect_variant_drift(pins, {"fmt": "13.0.0", "spdlog": "1.18.0"})
        drift.bump_affected_variants(rows)
        # Bumped once (1 -> 2), not twice (1 -> 3).
        self.assertIn("  number: 2\n", recipe.read_text())

    def test_report_states_which_half_the_run_acts_on(self):
        # Both PR bodies carry the full picture; the note keeps a reader from
        # taking the other half's table for this PR's scope.
        self.simple("alpha", ROOT_PIN)
        rows = [self.row("alpha", "gsl")]
        pins, _ = drift.variant_pins()
        variant_rows = drift.detect_variant_drift(pins, {"root_base": "6.40.04"})

        recipes = drift.render(rows, variant_rows, {}, scope="recipes")
        self.assertIn("bumps `build.number` only", recipes)
        self.assertIn("variant-drift", recipes)

        variants = drift.render(rows, variant_rows, {}, scope="variants")
        self.assertIn("advances variant pins only", variants)
        self.assertIn("channel-drift", variants)

        # A plain report acts on nothing, so it claims nothing.
        plain = drift.render(rows, variant_rows, {})
        self.assertNotIn("This PR", plain)

    def test_bump_variants_keeps_trailing_comments(self):
        variants = self.simple(
            "alpha", 'root_base:  # the ROOT series\n  - "6.40.2"  # lockstep\n'
        ).parent / "variants.yaml"
        text = drift.rewrite_variant_pin(variants, "root_base", "6.40.2", "6.40.04")
        self.assertEqual(
            text, 'root_base:  # the ROOT series\n  - "6.40.04"  # lockstep\n'
        )

    def test_partial_lockstep_is_refused(self):
        self.simple("alpha", ROOT_PIN)
        stray = self.simple("beta", ROOT_PIN)
        pins, _ = drift.variant_pins()
        rows = drift.detect_variant_drift(pins, {"root_base": "6.40.04"})
        # Someone moved one recipe out from under us between detect and bump.
        (stray.parent / "variants.yaml").write_text('root_base:\n  - "7.0.0"\n')
        report = drift.bump_affected_variants(rows)
        self.assertIn("not rewritten", report)
        alpha = (self.recipes / "alpha" / "variants.yaml").read_text()
        self.assertIn('  - "6.40.2"\n', alpha)


class PinningAlignmentTest(unittest.TestCase):
    """conda-forge-pinning caps unmigrated bleeding-edge releases."""

    @staticmethod
    def _make_tarball(files: dict[str, str]) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, content in files.items():
                raw = textwrap.dedent(content).lstrip().encode("utf-8")
                info = tarfile.TarInfo(name=f"conda-forge-pinning-feedstock-main/{name}")
                info.size = len(raw)
                tf.addfile(info, io.BytesIO(raw))
        return buf.getvalue()

    def test_parse_pinning_merges_active_migrations_and_skips_paused_and_win(self):
        tarball = self._make_tarball({
            "recipe/conda_build_config.yaml": """
                llvm_openmp:  # [osx]
                  - 18  # [osx]
                fortran_compiler:  # [unix or win]
                  - gfortran  # [unix]
                  - flang  # [win]
                fortran_compiler_version:  # [unix or win]
                  - 15  # [unix]
                  - 5  # [win64]
                libboost_devel:
                  - "1.88"
                fmt:
                  - '12.1'
                gsl:
                  - 2.7
                c_compiler_version:
                  - 15  # [linux]
                  - 2022  # [win]
                tbb_devel:
                  - '2023'
            """,
            "recipe/migrations/libboost190.yaml": """
                __migrator:
                  kind: version
                libboost_devel:
                  - "1.90"
            """,
            "recipe/migrations/gsl28.yaml": """
                __migrator:
                  kind: version
                gsl:
                  - "2.8"
            """,
            "recipe/migrations/paused_fmt.yaml": """
                __migrator:
                  kind: version
                  paused: true
                fmt:
                  - "13.0"
            """,
            "recipe/migrations/broken.yaml": ":\n  - [unclosed",
        })
        with contextlib.redirect_stderr(io.StringIO()):
            pins = drift.parse_conda_forge_pinning(tarball)
        self.assertEqual(pins["llvm-openmp"], "18")
        self.assertEqual(pins["fortran_compiler_version"], "15")
        self.assertEqual(pins["libboost-devel"], "1.90")
        self.assertEqual(pins["libboost"], "1.90")
        self.assertEqual(pins["fmt"], "12.1")
        self.assertEqual(pins["gsl"], "2.8")
        self.assertEqual(pins["tbb"], "2023")
        self.assertEqual(pins["c_compiler_version"], "15")

    def test_parse_pinning_keeps_selectors_that_also_permit_linux(self):
        tarball = self._make_tarball({
            "recipe/conda_build_config.yaml": """
                gsl:
                  - 2.7
                zlib:
                  - '1.3'
                  - '1.4'  # [win and not arm64]
            """,
            "recipe/migrations/gsl28.yaml": """
                __migrator:
                  kind: version
                gsl:
                  - 2.8  # [win and x86_64 or linux]
            """,
        })
        pins = drift.parse_conda_forge_pinning(tarball)
        self.assertEqual(pins["gsl"], "2.8")
        self.assertEqual(pins["zlib"], "1.3")

    def test_global_variant_drift_reports_behind_global_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            gv = Path(tmp) / "global-variants.yaml"
            gv.write_text(textwrap.dedent("""
                c_compiler_version:
                  - if: linux
                    then: "15"
                  - if: osx
                    then: "20"
                geant4:
                  - "11.5.0"
                libboost-devel:
                  - "1.90"
            """).lstrip())
            with mock.patch.object(drift, "GLOBAL_VARIANTS", gv):
                self.assertEqual(
                    drift.detect_global_variant_drift(
                        {"geant4": "11.5.0", "libboost-devel": "1.90"}
                    ),
                    [],
                )
                self.assertEqual(
                    drift.detect_global_variant_drift(
                        {"geant4": "11.6.0", "libboost-devel": "1.91"}
                    ),
                    [
                        ("geant4", "11.5.0", "11.6.0"),
                        ("libboost-devel", "1.90", "1.91"),
                    ],
                )

    def test_apply_pinning_tracks_newest_in_series_build(self):
        # The newest release is past the pin, but the pinned series has a
        # newer patch than the pin itself; that patch is the target.
        listings = {
            "tbb": [cf_file("tbb", v, 0, "linux-64")
                    for v in ("2022.3.0", "2023.0.0", "2023.1.0", "2024.0.0")],
            "fmt": [cf_file("fmt", "12.2.1", 0, "linux-64")],
        }
        effective = drift.apply_pinning(
            {"tbb": "2024.0.0", "fmt": "12.2.1"},
            {"tbb": "2023", "fmt": "12.1"},
            files_for=listings.get,
        )
        self.assertEqual(effective["tbb"], "2023.1.0")
        # No build in the pinned series: fall back to the pin.
        self.assertEqual(effective["fmt"], "12.1")
        self.assertTrue(drift.stale_constraint(">=2023.0,<2023.1.0a0", effective["tbb"]))

    def test_in_series_target_ignores_platforms_we_do_not_build(self):
        listings = {"tbb": [
            cf_file("tbb", "2023.0.0", 0, "linux-64"),
            cf_file("tbb", "2023.2.0", 0, "win-64"),
            cf_file("tbb", "2024.0.0", 0, "linux-64"),
        ]}
        effective = drift.apply_pinning(
            {"tbb": "2024.0.0"}, {"tbb": "2023"}, files_for=listings.get)
        self.assertEqual(effective["tbb"], "2023.0.0")
        self.assertFalse(drift.stale_constraint(">=2023.0,<2023.1.0a0", effective["tbb"]))

    def test_apply_pinning_only_lists_needed_names(self):
        def files_for(name):
            if name != "tbb":
                raise AssertionError(f"listed {name}")
            return [cf_file("tbb", "2023.1.0", 0, "noarch")]
        effective = drift.apply_pinning(
            {"tbb": "2024.0.0", "gaudi": "40.0"},
            {"tbb": "2023", "gaudi": "39.4"},
            files_for=files_for,
            needed={"tbb"},
        )
        self.assertEqual(effective, {"tbb": "2023.1.0", "gaudi": "39.4"})

    def test_apply_pinning_propagates_listing_errors(self):
        def broken(name):
            raise OSError("down")
        with self.assertRaises(OSError):
            drift.apply_pinning({"tbb": "2024.0.0"}, {"tbb": "2023"}, files_for=broken)

    def test_apply_pinning_caps_unmigrated_but_keeps_in_series_patch(self):
        raw = {
            "libboost": "1.93.0",
            "fmt": "12.2.1",
            "gsl": "2.9",
            "tbb": "2023.1.0",
            "acts-core": "48.2.0",
        }
        pins = {"libboost": "1.90", "fmt": "12.1", "gsl": "2.8", "tbb": "2023"}
        effective = drift.apply_pinning(raw, pins)
        self.assertEqual(effective["libboost"], "1.90")
        self.assertEqual(effective["fmt"], "12.1")
        self.assertEqual(effective["gsl"], "2.8")
        # 2023.1.0 matches 2023.*, so the exact in-series version is kept.
        self.assertEqual(effective["tbb"], "2023.1.0")
        # Unpinned packages track channeldata directly.
        self.assertEqual(effective["acts-core"], "48.2.0")


class FetchRetryTest(unittest.TestCase):
    """Transient failures are retried; definite answers are not."""

    def setUp(self):
        patcher = mock.patch.object(drift.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def http_error(self, code):
        err = urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO())
        self.addCleanup(err.close)
        return err

    def response(self, payload):
        resp = mock.MagicMock()
        resp.__enter__.return_value = io.BytesIO(payload)
        return resp

    def test_server_error_is_retried(self):
        with mock.patch.object(
            drift.urllib.request,
            "urlopen",
            side_effect=[self.http_error(503), self.response(b'{"ok": 1}')],
        ) as urlopen:
            self.assertEqual(drift.fetch_json("https://x"), {"ok": 1})
        self.assertEqual(urlopen.call_count, 2)

    def test_client_error_is_not_retried(self):
        with mock.patch.object(
            drift.urllib.request, "urlopen", side_effect=self.http_error(404)
        ) as urlopen:
            with self.assertRaises(urllib.error.HTTPError):
                drift.fetch_json("https://x")
        self.assertEqual(urlopen.call_count, 1)

    def test_gives_up_after_the_last_attempt(self):
        with mock.patch.object(
            drift.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("down"),
        ) as urlopen:
            with self.assertRaises(urllib.error.URLError):
                drift.fetch_json("https://x", attempts=3)
        self.assertEqual(urlopen.call_count, 3)


class MainTest(unittest.TestCase):
    """Exit codes: 2 on partial data, 1 on drift (check mode), else 0."""

    def run_main(self, argv=(), env=None):
        env = {"GITHUB_STEP_SUMMARY": "", "GITHUB_OUTPUT": "", **(env or {})}
        with mock.patch.object(drift.sys, "argv", ["check-channel-drift", *argv]), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.dict(drift.os.environ, env):
            return drift.main()

    def test_partial_repodata_is_refused(self):
        with fake_repodata({"linux-64": {}, "linux-aarch64": {}, "osx-arm64": {}, "noarch": OSError("boom")}):
            self.assertEqual(self.run_main(), 2)

    def _retired(self, conda_forge_files):
        """Patch a channel holding one no-recipe build of ``retired``."""
        repodata = {"packages.conda": {"a.conda": {
            "name": "retired", "version": "1", "build": "h0_1", "build_number": 1,
            "depends": ["gsl >=2.7,<2.8.0a0"],
        }}}
        stack = contextlib.ExitStack()
        stack.enter_context(fake_repodata(
            {"linux-64": repodata, "linux-aarch64": {}, "osx-arm64": {}, "noarch": {}}))
        stack.enter_context(mock.patch.object(
            drift, "conda_forge_versions", return_value={"gsl": "2.8"}))
        stack.enter_context(mock.patch.object(
            drift, "variant_pins", return_value=({}, {})))
        stack.enter_context(mock.patch.object(
            drift, "recipe_name_map", return_value={}))
        stack.enter_context(mock.patch.object(
            drift, "conda_forge_files", **conda_forge_files))
        self.enterContext(stack)

    def test_retired_package_is_not_drift(self):
        self._retired({"return_value": None})
        self.assertEqual(self.run_main(), 0)

    def test_shadowed_package_fails_check_mode_and_sets_output(self):
        self._retired({"return_value": [cf_file("retired", "1", 2, "linux-64")]})
        self.assertEqual(self.run_main(), 1)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "out")
            self.assertEqual(
                self.run_main(["--bump-recipes"], {"GITHUB_OUTPUT": str(out)}), 0)
            self.assertEqual(out.read_text(), "shadowed=1\n")

    def test_conda_forge_listing_failure_is_refused(self):
        self._retired({"side_effect": OSError("boom")})
        self.assertEqual(self.run_main(), 2)

    def test_clean_channel_exits_zero(self):
        with fake_repodata({"linux-64": {}, "linux-aarch64": {}, "osx-arm64": {}, "noarch": {}}), \
                mock.patch.object(drift, "conda_forge_versions", return_value={}), \
                mock.patch.object(drift, "variant_pins", return_value=({}, {})):
            self.assertEqual(self.run_main(), 0)

    def test_drift_fails_check_mode_but_not_bump_mode(self):
        repodata = {"packages.conda": {"a.conda": {
            "name": "alpha", "version": "1", "build": "h0", "build_number": 0,
            "depends": ["gsl >=2.7,<2.8.0a0"],
        }}}
        with fake_repodata({"linux-64": repodata, "linux-aarch64": {}, "osx-arm64": {}, "noarch": {}}), \
                mock.patch.object(drift, "conda_forge_versions",
                                  return_value={"gsl": "2.8"}), \
                mock.patch.object(drift, "variant_pins", return_value=({}, {})), \
                mock.patch.object(drift, "recipe_name_map",
                                  return_value={"alpha": Path("recipes/alpha/recipe.yaml")}), \
                mock.patch.object(drift, "bump_affected", return_value=""):
            self.assertEqual(self.run_main(), 1)
            self.assertEqual(self.run_main(["--bump-recipes"]), 0)


class ArgumentTest(unittest.TestCase):
    """The two bump modes are exclusive; the report cannot describe both."""

    def parse(self, argv):
        # argparse writes usage to stderr before raising SystemExit.
        with contextlib.redirect_stderr(io.StringIO()):
            return drift.build_parser().parse_args(argv)

    def test_both_bump_flags_are_rejected(self):
        with self.assertRaises(SystemExit):
            self.parse(["--bump-recipes", "--bump-variants"])

    def test_either_flag_alone_still_parses(self):
        # Guards against a parser that rejects everything.
        recipes = self.parse(["--bump-recipes"])
        self.assertTrue(recipes.bump_recipes)
        self.assertFalse(recipes.bump_variants)

        variants = self.parse(["--bump-variants"])
        self.assertTrue(variants.bump_variants)
        self.assertFalse(variants.bump_recipes)


if __name__ == "__main__":
    unittest.main()
