#!/usr/bin/env bash
# Install the pinned Phase 3 tools (kind, kubectl, opa). Every download is checked against its
# official SHA-256 before it is installed. Safe to run more than once.
set -euo pipefail

KIND_VERSION=v0.33.0
KIND_SHA256=aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d
KUBECTL_VERSION=v1.37.4        # same minor version as the kind node image (Kubernetes v1.37.0)
KUBECTL_SHA256=dbb78632a3ce9f64c5dbe98bf4200d3063ef67f806745cdf95caf0e1497f4ca8
OPA_VERSION=v1.23.3            # same as the Kaggle runs
OPA_SHA256=eb9f15fa31dcef64b0becae753dbd3e27ec6fe7641748614d4ea7903af50bd1c

BIN=/usr/local/bin
SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

install_bin() {
  local name=$1 url=$2 sha=$3
  curl -fsSL -o "$tmp/$name" "$url"
  if ! echo "$sha  $tmp/$name" | sha256sum -c - >/dev/null 2>&1; then
    echo "ERROR: checksum mismatch for $name ($url)" >&2
    exit 1
  fi
  chmod +x "$tmp/$name"
  $SUDO mv "$tmp/$name" "$BIN/$name"
  echo "installed $name ($BIN/$name)"
}

install_bin kind    "https://github.com/kubernetes-sigs/kind/releases/download/${KIND_VERSION}/kind-linux-amd64" "$KIND_SHA256"
install_bin kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" "$KUBECTL_SHA256"
install_bin opa     "https://github.com/open-policy-agent/opa/releases/download/${OPA_VERSION}/opa_linux_amd64_static" "$OPA_SHA256"

echo
echo "kind:    $(kind version)"
echo "kubectl: $(kubectl version --client 2>/dev/null | head -1)   [$(command -v kubectl)]"
echo "opa:     $(opa version | head -1)"
echo "docker:  $(docker info --format '{{.ServerVersion}}, {{.NCPU}} CPUs, {{.MemTotal}} bytes memory' 2>/dev/null || echo 'NOT RUNNING')"
if [ "$(command -v kubectl)" != "$BIN/kubectl" ]; then
  echo "WARNING: another kubectl comes first on PATH; use $BIN/kubectl" >&2
fi
