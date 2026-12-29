"""Recipe and variant YAML parsing shared by the ci/ checks.

Uses PyYAML (installed in both the ``lint`` and ``drift`` pixi environments).
Both scripts are run as ``python ci/<script>.py``, which puts this directory
on ``sys.path``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def _load_yaml(path: Path) -> dict[str, Any]:
    # BaseLoader keeps every scalar as its raw string (no float/bool coercion:
    # unquoted ``1.90`` stays ``"1.90"``, ``3.10`` stays ``"3.10"``).
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    return data if isinstance(data, dict) else {}


def _extract_values(raw: Any) -> list[str]:
    """Flatten a variant entry (scalars and ``if``/``then``/``else`` items)."""
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else [raw]
    out: list[str] = []
    for item in items:
        if isinstance(item, dict):
            for branch in ("then", "else"):
                if branch in item:
                    out.extend(_extract_values(item[branch]))
        else:
            out.append(str(item))
    return out


def read_variants(path: Path) -> dict[str, list[str]]:
    """Parse a ``variants.yaml`` into ``key -> [value, ...]``."""
    data = _load_yaml(path)
    out: dict[str, list[str]] = {}
    for key, val in data.items():
        if key in ("zip_keys", "pin_run_as_build"):
            continue
        out[str(key)] = _extract_values(val)
    return out


def read_global_pinned_keys(path: Path) -> frozenset[str]:
    """Variant keys held to a single value (per platform) in global-variants.yaml.

    A key counts as a pin (not a build matrix) if it has either a single
    unconditional scalar value, or conditional ``if``/``then`` entries where
    every branch resolves to a single scalar. Note that platform-conditional
    keys (e.g. ``c_stdlib`` on osx) are treated as pinned across all platforms.
    """
    if not path.is_file():
        return frozenset()
    data = _load_yaml(path)
    pinned: set[str] = set()
    for key, val in data.items():
        if key in ("zip_keys", "pin_run_as_build") or not isinstance(val, list) or not val:
            continue
        if len(val) == 1 and not isinstance(val[0], dict):
            pinned.add(str(key))
            continue
        if all(
            isinstance(item, dict)
            and all(
                not isinstance(item[b], (list, dict))
                for b in ("then", "else")
                if b in item
            )
            for item in val
        ):
            pinned.add(str(key))
    return frozenset(pinned)


def recipe_names(recipe: Path) -> list[str]:
    """Every package name a recipe publishes, in file order.

    Only ``package.name`` entries are returned (top-level for single-output
    recipes, or under ``outputs[].package.name`` for multi-output recipes).
    ``recipe.name`` and ``staging.name`` are ignored because they are never
    published as conda packages.
    """
    data = _load_yaml(recipe)
    names: list[str] = []
    pkg = data.get("package")
    if isinstance(pkg, dict) and "name" in pkg:
        name = str(pkg["name"])
        if not name.startswith("${{"):
            names.append(name)
    outputs = data.get("outputs")
    if isinstance(outputs, list):
        for out in outputs:
            if not isinstance(out, dict):
                continue
            out_pkg = out.get("package")
            if isinstance(out_pkg, dict) and "name" in out_pkg:
                name = str(out_pkg["name"])
                if not name.startswith("${{"):
                    names.append(name)
    return names


def _extract_dep_specs(entries: Any, out: dict[str, list[str]]) -> None:
    """Collect ``name -> [version spec, ...]`` from a requirements list.

    Includes ``if:``/``then:``/``else:`` branches. A bare name records an empty
    spec; Jinja entries (``${{ pin_compatible(...) }}``) are skipped.
    """
    if not isinstance(entries, list):
        entries = [entries] if entries is not None else []
    for entry in entries:
        if isinstance(entry, dict):
            for branch in ("then", "else"):
                if branch in entry:
                    _extract_dep_specs(entry[branch], out)
        elif isinstance(entry, str):
            tok = entry.strip().split()
            if tok and not tok[0].startswith("${{"):
                out.setdefault(tok[0], []).append(tok[1] if len(tok) > 1 else "")


def host_specs(recipe: Path) -> dict[str, list[str]]:
    """Version specs of every ``host:`` dependency of a recipe, by name.

    Multi-output recipes (including staging outputs) have their ``host:``
    blocks pooled, since one ``variants.yaml`` governs the entire recipe.
    ``if:``/``then:``/``else:`` branches are included.
    """
    data = _load_yaml(recipe)
    specs: dict[str, list[str]] = {}
    reqs = data.get("requirements")
    if isinstance(reqs, dict):
        _extract_dep_specs(reqs.get("host"), specs)
    outputs = data.get("outputs")
    if isinstance(outputs, list):
        for out in outputs:
            if not isinstance(out, dict):
                continue
            out_reqs = out.get("requirements")
            if isinstance(out_reqs, dict):
                _extract_dep_specs(out_reqs.get("host"), specs)
    return specs


def host_deps(recipe: Path) -> set[str]:
    """Dependency names appearing in any ``host:`` block of a recipe."""
    return set(host_specs(recipe))
