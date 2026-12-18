#!/usr/bin/env bash
# Ubuntu 24.04 with upstream vLLM's CPU wheel, for aarch64 or x86-64, as a
# directory to run under QEMU's user mode (or natively, for x86-64): the
# comparison for the riscv64 root that rootfs.sh builds.
#
#   spikes/blade-software/upstream-tree.sh OUT arm64|amd64
#
# Nothing is patched: vLLM 0.35.0's own +cpu wheel from its GitHub release,
# PyTorch from PyTorch's CPU index, everything else from PyPI.
set -euo pipefail

out=$(realpath -m "${1:?OUT}")
arch=${2:?arm64 or amd64}
case $arch in
  arm64) machine=aarch64; ports=http://ports.ubuntu.com/ubuntu-ports ;;
  amd64) machine=x86_64; ports=http://archive.ubuntu.com/ubuntu ;;
  *) echo "arm64 or amd64" >&2; exit 2 ;;
esac
tree=$out/tree-vllm-$arch
debs=$out/debs-$arch
rm -rf "$tree"
mkdir -p "$tree" "$debs"

docker pull -q --platform "linux/$arch" ubuntu:24.04 >/dev/null
cid=$(docker create --platform "linux/$arch" ubuntu:24.04 /bin/true)
docker export "$cid" | tar -x -C "$tree" --exclude='dev/*'
docker rm "$cid" >/dev/null
docker pull -q --platform linux/amd64 ubuntu:24.04 >/dev/null

if [ ! -e "$debs/.done" ]; then
  docker run --rm --platform linux/amd64 -v "$debs:/debs" ubuntu:24.04 bash -euc "
    sed -i 's/^Types: deb\$/Types: deb\nArchitectures: amd64/' \
      /etc/apt/sources.list.d/ubuntu.sources
    if [ $arch = arm64 ]; then
      printf 'Types: deb\nURIs: $ports\nSuites: noble noble-updates\nComponents: main universe\nArchitectures: arm64\n' \
        >/etc/apt/sources.list.d/ports.sources
      dpkg --add-architecture arm64
    fi
    apt-get update -qq
    apt-get install -qq -y --download-only -o Dir::Cache::archives=/debs \
      python3.12:$arch libgomp1:$arch libatomic1:$arch libnuma1:$arch \
      procps:$arch >/dev/null
    touch /debs/.done"
fi
for deb in "$debs"/*.deb; do
  dpkg-deb --fsys-tarfile "$deb" | tar -x -C "$tree" --keep-directory-symlink
done
ln -sf python3.12 "$tree/usr/bin/python3"

site=$tree/usr/local/lib/python3.12/dist-packages
mkdir -p "$site"
uv pip install --quiet --target "$site" \
  --python-platform "$machine-manylinux_2_39" --python-version 3.12 \
  --index-url https://pypi.org/simple/ \
  --extra-index-url https://download.pytorch.org/whl/cpu \
  --index-strategy unsafe-best-match --only-binary :all: \
  "vllm @ https://github.com/vllm-project/vllm/releases/download/v0.35.0/vllm-0.35.0+cpu-cp38-abi3-manylinux_2_39_$machine.whl"
uv run --quiet --no-project --python 3.12 python -m compileall -q -j 0 \
  "$tree/usr/lib/python3.12" "$site" >/dev/null || true

mkdir -p "$tree/blade" "$tree/models"
cp -r "$(dirname "$0")/steps" "$tree/blade/"
cp -r "$out/models/SmolLM2-135M" "$tree/models/llm"
du -sh "$tree"
