#!/usr/bin/env bash
# Refresh the sha256 values (and reset build.number to 0 on version bumps) in
# a rattler-build recipe after Renovate bumps context.version. The source URLs
# are taken from `rattler-build --render-only` rather than by substituting the
# version textually, so templated tag forms (`v${{ version | replace(".", "-") }}`,
# `${{ tag }}`, ...) resolve exactly as they do in a real build. Multi-source
# recipes are handled as long as every url source carries a sha256: the n-th
# `sha256:` line in the file is matched to the n-th rendered url source.
#
# When BASE_REF is set (as in finalize-renovate-pr.yml) and context.version
# changed relative to origin/${BASE_REF}, the top-level build.number is reset
# to 0.
#
# Needs rattler-build and jq on PATH.
#
# Usage: ci/finalize-recipe-bump.sh path/to/recipe.yaml [more.yaml ...]
#
# Idempotent: re-running on an already-correct file is a no-op.
set -euo pipefail

repo_root=$(cd "$(dirname "$0")/.." && pwd)
global_variants="$repo_root/global-variants.yaml"

sha256_stdin() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum | cut -d' ' -f1
  else
    shasum -a 256 | cut -d' ' -f1
  fi
}

extract_context_version() {
  awk '
    /^context:[[:space:]]*$/ { in_ctx = 1; next }
    in_ctx && /^[^[:space:]#]/ { in_ctx = 0 }
    in_ctx && /^[[:space:]]+version:[[:space:]]*"/ {
      sub(/^[[:space:]]+version:[[:space:]]*"/, "")
      sub(/".*$/, "")
      print
      exit
    }
  '
}

# Reset the top-level build.number to 0: the literal `number: N`, or, for
# `number: ${{ build_number }}`, the `build_number: N` in the context block.
# Returns 1 if the recipe has neither form, so the caller can say so.
reset_top_level_build_number() {
  local recipe=$1
  local key='number'
  local block='build'
  local status=0
  if awk '
    /^build:[[:space:]]*$/ { in_build = 1; next }
    in_build && /^[^[:space:]#]/ { in_build = 0 }
    in_build && /^[[:space:]]+number:[[:space:]]*\$\{\{[[:space:]]*build_number[[:space:]]*\}\}/ { found = 1 }
    END { exit !found }
  ' "$recipe"; then
    key='build_number'
    block='context'
  fi
  awk -v block="$block" -v key="$key" '
    BEGIN { done = 0 }
    $0 ~ "^" block ":[[:space:]]*$" { in_block = 1; print; next }
    in_block && /^[^[:space:]#]/ { in_block = 0 }
    in_block && !done && $0 ~ "^[[:space:]]+" key ":[[:space:]]*[0-9]+([[:space:]]*#.*)?[[:space:]]*$" {
      sub(/[0-9]+/, "0")
      done = 1
    }
    { print }
    END { exit done ? 0 : 3 }
  ' "$recipe" > "$recipe.tmp" || status=$?
  case $status in
    0) mv "$recipe.tmp" "$recipe" || exit 1 ;;
    3) rm -f "$recipe.tmp"; return 1 ;;
    *)
      rm -f "$recipe.tmp"
      echo "error: could not rewrite $recipe" >&2
      exit 1
      ;;
  esac
}

variant_args=()
if [ -f "$global_variants" ]; then
  variant_args=(--variant-config "$global_variants")
fi

for recipe in "$@"; do
  if [ ! -f "$recipe" ]; then
    echo "skip: $recipe (not a file)" >&2
    continue
  fi
  dir=$(dirname "$recipe")

  # If BASE_REF is set and context.version changed relative to origin/$BASE_REF,
  # reset the top-level build.number to 0.
  if [ -n "${BASE_REF:-}" ]; then
    old_ver=$(git show "origin/${BASE_REF}:${recipe}" 2>/dev/null | extract_context_version || true)
    new_ver=$(extract_context_version < "$recipe" || true)
    if [ -n "$old_ver" ] && [ -n "$new_ver" ] && [ "$old_ver" != "$new_ver" ]; then
      if reset_top_level_build_number "$recipe"; then
        echo "[$recipe] version $old_ver -> $new_ver; ensured build.number=0" >&2
      else
        echo "[$recipe] version $old_ver -> $new_ver; WARNING: no literal build number to reset, check build.number by hand" >&2
      fi
    fi
  fi

  # Render for linux-64 (the universal target platform here) so linux-64-only
  # recipes still render when this script is run locally on macOS or arm64.
  # rattler-build auto-loads $dir/variants.yaml alongside global-variants.yaml.
  rendered=$(
    rattler-build build --render-only \
      --recipe "$dir" \
      --target-platform linux-64 \
      "${variant_args[@]}"
  )
  mapfile -t urls < <(
    jq -r '[.[] | .recipe | (.staging_caches[]?.source[]?, .source[]?)
                | select(type == "object" and has("url") and has("sha256")) | .url]
               | reduce .[] as $u ([]; if any(.[]; . == $u) then . else . + [$u] end)
               | .[]' <<< "$rendered"
  )
  if [ ${#urls[@]} -eq 0 ]; then
    echo "skip: $recipe (no url source with sha256)" >&2
    continue
  fi

  sha_count=$(grep -cE '^[[:space:]]+(- )?sha256:[[:space:]]*[a-f0-9]{64}' "$recipe" || true)
  if [ "$sha_count" -ne ${#urls[@]} ]; then
    echo "error: $recipe has $sha_count sha256 lines but ${#urls[@]} url sources;" \
         "refresh it manually" >&2
    exit 1
  fi

  for i in "${!urls[@]}"; do
    url=${urls[$i]}
    new_sha=$(curl -fsSL --retry 3 "$url" | sha256_stdin)
    # Replace the (i+1)-th sha256 value in the file.
    awk -v n=$((i + 1)) -v sha="$new_sha" '
      /^[[:space:]]+(- )?sha256:[[:space:]]*[a-f0-9]{64}/ && ++seen == n {
        sub(/[a-f0-9]{64}/, sha)
      }
      { print }
    ' "$recipe" > "$recipe.tmp"
    mv "$recipe.tmp" "$recipe"
    echo "[$recipe] $url sha256=$new_sha" >&2
  done
done
