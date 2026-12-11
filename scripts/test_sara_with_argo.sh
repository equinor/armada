#!/usr/bin/env bash
set -euo pipefail

kind_version=v0.29.0
argo_version=v3.7.18
workdir=$(mktemp -d)
cluster="armada-sara-$(uuidgen | tr '[:upper:]' '[:lower:]' | cut -c1-8)"
kind_bin="$workdir/kind"
export ARMADA_ARGO_KUBECONFIG="$workdir/kubeconfig"
export ARMADA_ARGO_NODE="$cluster-control-plane"

cleanup() {
    if [ -x "$kind_bin" ]; then
        "$kind_bin" delete cluster --name "$cluster"
    fi
    rm -f "$kind_bin" "$ARMADA_ARGO_KUBECONFIG" "$workdir/kind.sha256sum"
    rmdir "$workdir"
}
trap cleanup EXIT

case "$(uname -m)" in
    x86_64) arch=amd64 ;;
    arm64|aarch64) arch=arm64 ;;
    *) echo "Unsupported kind architecture: $(uname -m)" >&2; exit 1 ;;
esac
os=$(uname -s | tr '[:upper:]' '[:lower:]')
url="https://github.com/kubernetes-sigs/kind/releases/download/$kind_version/kind-$os-$arch"
curl -fsSL "$url" -o "$kind_bin"
curl -fsSL "$url.sha256sum" -o "$workdir/kind.sha256sum"
expected=$(cut -d ' ' -f1 "$workdir/kind.sha256sum")
actual=$(shasum -a 256 "$kind_bin" | cut -d ' ' -f1)
if [ "$actual" != "$expected" ]; then
    echo "kind $kind_version download checksum does not match" >&2
    exit 1
fi
chmod +x "$kind_bin"
"$kind_bin" create cluster --name "$cluster" --kubeconfig "$ARMADA_ARGO_KUBECONFIG" --wait 120s
kubectl --kubeconfig "$ARMADA_ARGO_KUBECONFIG" create namespace argo
kubectl --kubeconfig "$ARMADA_ARGO_KUBECONFIG" apply --server-side -n argo \
    -f "https://github.com/argoproj/argo-workflows/releases/download/$argo_version/install.yaml"
kubectl --kubeconfig "$ARMADA_ARGO_KUBECONFIG" -n argo rollout status deploy/workflow-controller --timeout=180s

if [ "$#" -eq 0 ]; then
    set -- robotics_integration_tests/test_simple_mission_is_successful.py
fi
uv run --frozen pytest --sara-argo "$@"
