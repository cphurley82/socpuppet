#!/bin/sh
# ccache, the compiler cache a macOS wheel's build goes through, where this
# Mac has none. cibuildwheel runs this once, before the first wheel
# (pyproject.toml's before-all).
#
# It is the build ccache's own project publishes, one program for Intel and
# Apple silicon, into ~/.local/bin, which pyproject.toml puts on the PATH of
# the wheels' builds. Not Homebrew's: Homebrew builds nothing for an Intel
# Mac any more, so there `brew install ccache` compiles ccache's whole tree
# of dependencies, LLVM among them, for more than the six hours a job of
# CI's may take (docs/upstream.md).

set -eu

version=4.14.4
sha256=de1429cbcd37d761c5b01153aa99f6f7df7b9a6796d0bd6661bea72782954c72

if command -v ccache > /dev/null; then
  exit 0
fi

name="ccache-$version-darwin"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
curl --fail --silent --show-error --location --retry 5 --retry-all-errors \
  --output "$scratch/ccache.tar.gz" \
  "https://github.com/ccache/ccache/releases/download/v$version/$name.tar.gz"
if ! echo "$sha256  $scratch/ccache.tar.gz" | shasum -a 256 -c -; then
  echo "❌ What was fetched is not ccache $version: its SHA-256 is not the" \
    "one tools/macos_ccache.sh names. Run this again; if you changed the" \
    "version there, change the sum with it." >&2
  exit 1
fi
tar -xzf "$scratch/ccache.tar.gz" -C "$scratch"
mkdir -p "$HOME/.local/bin"
cp "$scratch/$name/ccache" "$HOME/.local/bin/ccache"
