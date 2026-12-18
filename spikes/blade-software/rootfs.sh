#!/usr/bin/env bash
# A riscv64 root filesystem with Python, PyTorch and (optionally) vLLM,
# built on an x86-64 machine with Docker and uv, and no root.
#
#   spikes/blade-software/rootfs.sh OUT [torch|vllm]
#
# OUT/tree is the filesystem as a directory; OUT/rootfs-<kind>.ext4 is it as an
# ext4 image for the host's virtio disk. Nothing riscv64 is run: Ubuntu's base
# is exported from its image, Python's packages are unpacked from Ubuntu's
# riscv64 ports by apt in an x86 container, and the wheels are unpacked by uv
# for riscv64 from RISE's index (https://pypi.riseproject.dev).
set -euo pipefail

out=$(realpath -m "${1:?OUT}")
kind=${2:-torch}
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$out"
tree=$out/tree-$kind
rm -rf "$tree"
mkdir -p "$tree" "$out/debs"

# 1. Ubuntu 24.04's base for riscv64: glibc 2.39, which RISE's
#    manylinux_2_39 wheels ask for.
docker pull -q --platform linux/riscv64 ubuntu:24.04 >/dev/null
cid=$(docker create --platform linux/riscv64 ubuntu:24.04 /bin/true)
docker export "$cid" | tar -x -C "$tree" --exclude='dev/*'
docker rm "$cid" >/dev/null

# 2. Python 3.12 and what it links, as riscv64 .debs, resolved by apt in an
#    x86 container that has riscv64 as a foreign architecture.
if [ ! -e "$out/debs/.done" ]; then
  docker run --rm --platform linux/amd64 -v "$out/debs:/debs" ubuntu:24.04 bash -euc '
    sed -i "s/^Types: deb$/Types: deb\nArchitectures: amd64/" \
      /etc/apt/sources.list.d/ubuntu.sources
    cat >/etc/apt/sources.list.d/ports.sources <<EOF
Types: deb
URIs: http://ports.ubuntu.com/ubuntu-ports
Suites: noble noble-updates
Components: main universe
Architectures: riscv64
EOF
    dpkg --add-architecture riscv64
    apt-get update -qq
    cd /debs
    apt-get install -qq -y --download-only -o Dir::Cache::archives=/debs \
      python3.12:riscv64 libgomp1:riscv64 libopenblas0-pthread:riscv64 \
      procps:riscv64 iproute2:riscv64 libatomic1:riscv64 libnuma1:riscv64 >/dev/null
    touch /debs/.done'
fi
# Through tar, which keeps Ubuntu's /bin -> usr/bin links that
# dpkg-deb -x would replace with directories.
for deb in "$out"/debs/*.deb; do
  dpkg-deb --fsys-tarfile "$deb" | tar -x -C "$tree" --keep-directory-symlink
done
ln -sf python3.12 "$tree/usr/bin/python3"

# 3. The wheels, unpacked for riscv64. vLLM brings PyTorch at its own pin.
site=$tree/usr/local/lib/python3.12/dist-packages
mkdir -p "$site"
uvpip() {
  uv pip install --quiet --target "$site" \
    --python-platform riscv64-unknown-linux --python-version 3.12 \
    --index-url https://pypi.riseproject.dev/simple/ \
    --extra-index-url https://pypi.org/simple/ \
    --index-strategy unsafe-best-match --only-binary :all: "$@"
}
case $kind in
  torch) uvpip torch==2.14.0 numpy transformers ;;
  vllm)
    # RISE's vLLM, then what it asks for, but oss-harmony (OpenAI's
    # harmony format, for gpt-oss), which has no riscv64 wheel anywhere.
    uvpip --no-deps vllm==0.32.0
    uvpip -r "$here/vllm-requirements.txt"
    cp -r "$here/stubs/openai_harmony" "$site/"
    # vLLM's CPU stand-in for a Triton kernel takes the kernel's old
    # arguments: the one patch to vLLM's own code.
    patch -s -d "$site" -p1 <"$here/vllm-cpu-slot-mapping.patch" ;;
  *) echo "kind is torch or vllm" >&2; exit 2 ;;
esac

# 4. Python's bytecode, compiled here: it is the same on every machine, and a
#    guest that compiled it at its first import would time the compiler.
uv run --quiet --no-project --python 3.12 python -m compileall -q -j 0 \
  -d /usr/lib/python3.12 "$tree/usr/lib/python3.12" "$site" >/dev/null || true

# 5. An init for the guest, and the steps it times.
install -m 755 "$here/guest-init" "$tree/sbin/blade-init"
mkdir -p "$tree/blade"
cp -r "$here/steps" "$tree/blade/"

# 6. The smallest model that is honestly an LLM: SmolLM2-135M (Apache-2.0,
#    Hugging Face's), a Llama of 135 million parameters, 270 MB in bf16.
llm=$out/models/SmolLM2-135M
mkdir -p "$llm"
for f in config.json generation_config.json model.safetensors \
  tokenizer.json tokenizer_config.json special_tokens_map.json; do
  [ -s "$llm/$f" ] || curl -sfL -o "$llm/$f" \
    "https://huggingface.co/HuggingFaceTB/SmolLM2-135M/resolve/main/$f"
done
mkdir -p "$tree/models"
cp -r "$llm" "$tree/models/llm"

# 7. The ext4 image, with room to spare, made without root.
size=$(( $(du -sm "$tree" | cut -f1) * 13 / 10 + 256 ))
rm -f "$out/rootfs-$kind.ext4"
mke2fs -q -t ext4 -d "$tree" -L blade "$out/rootfs-$kind.ext4" "${size}M"
du -sh "$tree" "$out/rootfs-$kind.ext4"
