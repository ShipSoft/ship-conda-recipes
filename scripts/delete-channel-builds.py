#!/usr/bin/env python3
"""Delete package builds from a prefix.dev channel (dry-run by default).

Prefix.dev's web UI yank keeps builds in ``repodata.json`` where strict
channel priority still sees them. Retiring an upstreamed package or temporary
override requires the delete API:

    DELETE https://prefix.dev/api/v1/delete/<channel>/<subdir>/<filename>

This script lists matching builds from repodata and prints the deletions it
would perform. Pass ``--confirm`` (with ``PREFIX_API_KEY`` or
``PREFIX_DEV_API_KEY`` set) to execute them, and ``--reindex`` to trigger a
repodata reindex on each affected subdir afterwards.

By default only platform subdirs (``linux-64``, ``linux-aarch64``,
``osx-arm64``) are searched so a shared ``noarch`` build still needed on
another platform is not deleted by accident. Pass ``--include-noarch`` or
``--subdir noarch`` explicitly when retiring a noarch package.

Examples:
    python scripts/delete-channel-builds.py --package pythia8
    python scripts/delete-channel-builds.py --package root --package root_base --subdir linux-64
    PREFIX_API_KEY=... python scripts/delete-channel-builds.py --package evtgen --confirm --reindex
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_CHANNEL = "ship-experiment/stable"
PLATFORM_SUBDIRS = ("linux-64", "linux-aarch64", "osx-arm64")
REPODATA_URL = "https://prefix.dev/{channel}/{subdir}/repodata.json"
# The API takes the channel as one path component: a namespaced channel such
# as ship-experiment/stable must be written ship-experiment%2Fstable, or the
# part after the slash is read as the subdir.
DELETE_URL = "https://prefix.dev/api/v1/delete/{channel}/{subdir}/{filename}"
REINDEX_URL = "https://prefix.dev/api/v1/reindex/{channel}/{subdir}"
USER_AGENT = "ship-delete-channel-builds/1"
# prefix.dev answers 404 for a subdir until its first upload. Only these
# subdirs may lack repodata; a 404 elsewhere means a wrong channel or a broken
# index, and a cleanup that skipped it would look complete.
MAY_BE_EMPTY = frozenset({"osx-arm64"})


def fetch_repodata(channel: str, subdir: str) -> dict | None:
    url = REPODATA_URL.format(channel=channel, subdir=subdir)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def matching_files(
    channel: str,
    subdirs: list[str],
    packages: set[str],
    version: str | None,
    build: str | None,
) -> tuple[list[tuple[str, str, dict]], list[str]]:
    """Return the matching builds and the subdirs whose repodata was read.

    Raises SystemExit if a subdir outside MAY_BE_EMPTY has no repodata.
    """
    hits: list[tuple[str, str, dict]] = []
    searched: list[str] = []
    for subdir in subdirs:
        repodata = fetch_repodata(channel, subdir)
        if repodata is None:
            if subdir not in MAY_BE_EMPTY:
                raise SystemExit(
                    f"error: no repodata for {channel}/{subdir} (HTTP 404); "
                    "check the channel name. Nothing was deleted."
                )
            print(f"note: {channel}/{subdir} has no uploads yet, skipped.", file=sys.stderr)
            continue
        searched.append(subdir)
        records = {**repodata.get("packages", {}), **repodata.get("packages.conda", {})}
        for filename, rec in sorted(records.items()):
            if rec.get("name") not in packages:
                continue
            if version is not None and rec.get("version") != version:
                continue
            if build is not None and rec.get("build") != build:
                continue
            hits.append((subdir, filename, rec))
    return hits, searched


def delete_file(channel: str, subdir: str, filename: str, api_key: str) -> None:
    url = DELETE_URL.format(
        channel=urllib.parse.quote(channel, safe=""), subdir=subdir, filename=filename
    )
    req = urllib.request.Request(
        url,
        method="DELETE",
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        resp.read()


def reindex_subdir(channel: str, subdir: str, api_key: str) -> None:
    url = REINDEX_URL.format(channel=urllib.parse.quote(channel, safe=""), subdir=subdir)
    req = urllib.request.Request(
        url,
        method="POST",
        data=b"",
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        resp.read()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--channel",
        default=DEFAULT_CHANNEL,
        help=f"prefix.dev channel (default: {DEFAULT_CHANNEL})",
    )
    ap.add_argument(
        "--subdir",
        action="append",
        dest="subdirs",
        help="limit to subdir(s) (repeatable; default: platform subdirs only)",
    )
    ap.add_argument(
        "--include-noarch",
        action="store_true",
        help="also search noarch (omitted by default to avoid deleting shared noarch builds)",
    )
    ap.add_argument(
        "--package",
        action="append",
        required=True,
        dest="packages",
        help="package name to match (repeatable, required)",
    )
    ap.add_argument("--version", help="match only this exact package version")
    ap.add_argument("--build", help="match only this exact build string")
    ap.add_argument(
        "--confirm",
        action="store_true",
        help="actually delete matching builds (requires PREFIX_API_KEY or PREFIX_DEV_API_KEY)",
    )
    ap.add_argument(
        "--reindex",
        action="store_true",
        help="trigger POST /api/v1/reindex/<channel>/<subdir> for each modified subdir",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.subdirs:
        subdirs = list(dict.fromkeys(args.subdirs))
    else:
        subdirs = list(PLATFORM_SUBDIRS)
    if args.include_noarch and "noarch" not in subdirs:
        subdirs.append("noarch")

    hits, searched = matching_files(
        args.channel,
        subdirs,
        set(args.packages),
        args.version,
        args.build,
    )
    if not hits:
        print(f"No matching builds found on {args.channel} (searched: {', '.join(searched) or 'none'}).")
        return 0

    for subdir, filename, rec in hits:
        print(
            f"{subdir}/{filename}  "
            f"({rec.get('name')} {rec.get('version')} {rec.get('build')})"
        )
    if any(subdir == "noarch" for subdir, _, _ in hits):
        print(
            "\nwarning: matched noarch build(s); verify no platform still relies on "
            "them before deleting.",
            file=sys.stderr,
        )

    if not args.confirm:
        print(
            f"\nDry run: {len(hits)} build(s) matched. "
            "Re-run with --confirm (and PREFIX_API_KEY or PREFIX_DEV_API_KEY set) to delete."
        )
        return 0

    api_key = (
        os.environ.get("PREFIX_API_KEY", "").strip()
        or os.environ.get("PREFIX_DEV_API_KEY", "").strip()
    )
    if not api_key:
        print(
            "error: PREFIX_API_KEY (or PREFIX_DEV_API_KEY) must be set with --confirm",
            file=sys.stderr,
        )
        return 2

    deleted = 0
    failed = 0
    touched_subdirs: set[str] = set()
    for subdir, filename, _rec in hits:
        try:
            delete_file(args.channel, subdir, filename, api_key)
        except (urllib.error.URLError, TimeoutError) as exc:
            print(f"failed:  {args.channel}/{subdir}/{filename}: {exc}", file=sys.stderr)
            failed += 1
        else:
            print(f"deleted: {args.channel}/{subdir}/{filename}")
            deleted += 1
            touched_subdirs.add(subdir)

    if args.reindex and touched_subdirs:
        for subdir in sorted(touched_subdirs):
            try:
                reindex_subdir(args.channel, subdir, api_key)
            except (urllib.error.URLError, TimeoutError) as exc:
                print(f"failed reindex: {args.channel}/{subdir}: {exc}", file=sys.stderr)
                failed += 1
            else:
                print(f"reindexed: {args.channel}/{subdir}")

    print(f"\nSummary: {deleted} deleted, {failed} failed on {args.channel}.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
