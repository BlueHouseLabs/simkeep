#!/bin/sh
# Point Formula/simkeep.rb at a release tag's tarball. Run after pushing the tag.
set -eu
version="${1:?usage: scripts/update-formula.sh 0.1.0}"
code_version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' simkeep/__init__.py)
[ "$version" = "$code_version" ] || { echo "simkeep/__init__.py says $code_version, not $version" >&2; exit 1; }
url="https://github.com/bluehouselabs/simkeep/archive/refs/tags/v$version.tar.gz"
tarball=$(mktemp)
trap 'rm -f "$tarball"' EXIT
curl -fsSL -o "$tarball" "$url" || {
    echo "could not download $url: push the tag first (git push origin v$version)" >&2
    exit 1
}
[ -s "$tarball" ] || { echo "$url is empty" >&2; exit 1; }
sha=$(shasum -a 256 "$tarball" | cut -d' ' -f1)
sed -i '' -e "s|^  url \".*\"|  url \"$url\"|" -e "s|^  sha256 \".*\"|  sha256 \"$sha\"|" Formula/simkeep.rb
echo "Formula/simkeep.rb -> v$version ($sha)"
