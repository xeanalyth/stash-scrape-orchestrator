#!/usr/bin/env bash
# Build the Stash plugin package index for GitHub Pages.
#
# Output:
#   <outdir>/index.yml
#   <outdir>/ScrapeOrchestrator.zip
#
# The zip is built from the tracked contents of plugin/ at HEAD, so runtime
# files (queue.json, image-cache/, locks, logs) never reach a published
# package. Run from the repository root.
set -euo pipefail

outdir="${1:-_site}"
plugin_dir="plugin"
manifest="$plugin_dir/manifest"
plugin_yml="$plugin_dir/ScrapeOrchestrator.yml"

field() {
    # field <file> <key>: first top-level "key: value" (quoted value unquoted)
    grep -m 1 "^$2:" "$1" | cut -d' ' -f2- \
        | sed -e 's/\r//' -e 's/^"\(.*\)"$/\1/' || true
}

plugin_id="$(field "$manifest" id)"
name="$(field "$manifest" name)"
description="$(awk '/^  description:/ {
    sub(/^  description:[[:space:]]*/, "")
    print
    exit
}' "$manifest")"
base_version="$(field "$plugin_yml" version)"
commit="$(git log -n 1 --pretty=format:%h -- "$plugin_dir")"
updated="$(TZ=UTC0 git log -n 1 --date="format-local:%F %T" \
    --pretty=format:%ad -- "$plugin_dir")"
version="${base_version}-${commit}"

requires=()
while IFS= read -r dep; do
    [ -n "$dep" ] && requires+=("$dep")
done < <(awk '
    /^requires:/ { flag = 1; next }
    /^[^[:space:]]/ { flag = 0 }
    flag && /^[[:space:]]*-[[:space:]]*/ {
        sub(/^[[:space:]]*-[[:space:]]*/, "")
        print
    }
' "$manifest")

if [ -z "$plugin_id" ]; then
    echo "could not read the plugin id from $manifest" >&2
    exit 1
fi

rm -rf "$outdir"
mkdir -p "$outdir"

zipfile="$(realpath "$outdir/$plugin_id.zip")"
git archive --format=zip --output="$zipfile" "HEAD:$plugin_dir"
sha="$(sha256sum "$zipfile" | cut -d' ' -f1)"

{
    echo "- id: $plugin_id"
    echo "  name: $name"
    echo "  metadata:"
    echo "    description: $description"
    echo "  version: $version"
    echo "  date: $updated"
    echo "  path: $plugin_id.zip"
    echo "  sha256: $sha"
    if [ "${#requires[@]}" -gt 0 ]; then
        echo "  requires:"
        for dep in "${requires[@]}"; do
            echo "    - $dep"
        done
    fi
    echo ""
} > "$outdir/index.yml"

echo "Built $outdir/index.yml ($plugin_id $version)"
