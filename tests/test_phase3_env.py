"""Unit tests for the Phase 3 cluster helpers (no cluster or Docker needed)."""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "phase3" / "kind_cluster.py"
_spec = importlib.util.spec_from_file_location("kind_cluster", _PATH)
kc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kc)


@pytest.mark.parametrize("q,expected", [("4", 4000), ("100m", 100), ("2.5", 2500), ("0", 0), (0, 0), ("1333m", 1333)])
def test_cpu_millicores(q, expected):
    assert kc.cpu_millicores(q) == expected


@pytest.mark.parametrize("q,expected", [
    ("50Mi", 50 * 2 ** 20), ("16314920Ki", 16314920 * 1024), ("1Gi", 2 ** 30),
    ("1G", 10 ** 9), ("128974848", 128974848), (0, 0), ("100M", 10 ** 8),
])
def test_mem_bytes(q, expected):
    assert kc.mem_bytes(q) == expected


def test_mem_bytes_rejects_garbage():
    with pytest.raises(ValueError):
        kc.mem_bytes("12Qi")


def test_scaled_targets_scale_3():
    t = kc.scaled_targets(3)
    assert t == {"worker-1": {"cpu_m": 2667, "mem_mi": 5461},
                 "worker-2": {"cpu_m": 1333, "mem_mi": 2731},
                 "worker-3": {"cpu_m": 1333, "mem_mi": 2731}}


def test_scaled_targets_scale_1_matches_emulator():
    t = kc.scaled_targets(1)
    assert t["worker-1"] == {"cpu_m": 8000, "mem_mi": 16384}
    assert t["worker-2"] == {"cpu_m": 4000, "mem_mi": 8192}


def test_pod_requests_sum_init_and_overhead():
    pod = {"spec": {
        "containers": [{"resources": {"requests": {"cpu": "100m", "memory": "50Mi"}}},
                       {"resources": {"requests": {"cpu": "50m"}}},
                       {}],
        "initContainers": [{"resources": {"requests": {"cpu": "500m", "memory": "10Mi"}}}],
        "overhead": {"cpu": "10m", "memory": "1Mi"},
    }}
    cpu, mem = kc.pod_requests(pod)
    assert cpu == 500 + 10              # the init container is larger than the containers' sum
    assert mem == (50 + 1) * 2 ** 20    # the containers' sum is larger than the init container


def test_set_system_reserved_appends_and_replaces():
    base = "apiVersion: kubelet.config.k8s.io/v1beta1\nkind: KubeletConfiguration\nevictionHard:\n  memory.available: 100Mi\n"
    once = kc.set_system_reserved(base, 1000, 2000)
    assert once.endswith("systemReserved:\n  cpu: 1000m\n  memory: 2000Mi\n")
    assert "evictionHard:\n  memory.available: 100Mi" in once
    twice = kc.set_system_reserved(once, 1200, 2100)
    assert twice.count("systemReserved:") == 1
    assert "cpu: 1200m" in twice and "cpu: 1000m" not in twice
    assert "evictionHard:\n  memory.available: 100Mi" in twice


def test_set_system_reserved_keeps_keys_after_block():
    text = "kind: KubeletConfiguration\nsystemReserved:\n  cpu: 5m\n  memory: 5Mi\nstaticPodPath: /etc/kubernetes/manifests\n"
    out = kc.set_system_reserved(text, 7, 8)
    assert "staticPodPath: /etc/kubernetes/manifests" in out
    assert "cpu: 5m" not in out and "cpu: 7m" in out


def test_node_image_is_pinned_by_digest():
    assert "@sha256:" in kc.NODE_IMAGE
