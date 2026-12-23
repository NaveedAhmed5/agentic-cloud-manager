"""Phase 3 environment: a real Kubernetes cluster (kind) sized like the emulator, scaled down.

The emulator has 1 control-plane and 3 workers (worker-1: 8 cores / 16384 MiB, worker-2 and worker-3:
4 cores / 8192 MiB). A Codespaces machine has 4 CPUs and about 16 GB, and every kind node sees the
whole machine, so the workers are scaled down by SCALE (default 3): every node size here, and later
every pod request, is divided by the same factor.

How the node sizes are set
- Each kind node is a Docker container whose kubelet reports the machine's CPU and memory as capacity.
- We set the kubelet's systemReserved on each worker so that, after Kubernetes' own pods on that node
  (kindnet, kube-proxy) are counted, the CPU and memory free for our pods equals the scaled target.
  One correction pass absorbs the kubelet's eviction threshold, whatever it is.
- CoreDNS and the local-path provisioner are moved to the control-plane so that worker overhead is
  only the per-node DaemonSets.
- The control-plane keeps its full size; it is tainted NoSchedule, as in the emulator, so it takes no pods.

Commands
    python phase3/kind_cluster.py up        # create the cluster and size the workers
    python phase3/kind_cluster.py check     # print free CPU / memory per worker vs the target
    python phase3/kind_cluster.py smoke     # real scheduling test: exact fit runs, 1m more is refused
    python phase3/kind_cluster.py down      # delete the cluster

`check` writes phase3/out/cluster_check.json. Rounding to whole millicores and MiB is reported there.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.k8s_env import K8sMultiNodeEmulator  # noqa: E402

CLUSTER = "guardedge"
NODE_IMAGE = "kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5"
DEFAULT_SCALE = 3
LABEL = "guardedge.io/emulator-node"
KUBELET_CONFIG = "/var/lib/kubelet/config.yaml"
OUT_DIR = PROJECT_ROOT / "phase3" / "out"
SMOKE_NS = "guardedge-env-check"
PAUSE_IMAGE = "registry.k8s.io/pause:3.10"
CP_TAINT = "node-role.kubernetes.io/control-plane"

# Second scheduler profile: the documented bin-packing setup (NodeResourcesFit with MostAllocated).
# The default profile is left exactly as kubeadm configures it.
MOST_PROFILE = "guardedge-mostallocated"
SCHED_CONFIG_PATH = "/etc/kubernetes/guardedge-scheduler.yaml"
SCHED_MANIFEST = "/etc/kubernetes/manifests/kube-scheduler.yaml"
SCHED_CONFIG = f"""apiVersion: kubescheduler.config.k8s.io/v1
kind: KubeSchedulerConfiguration
clientConnection:
  kubeconfig: /etc/kubernetes/scheduler.conf
profiles:
- schedulerName: default-scheduler
- schedulerName: {MOST_PROFILE}
  pluginConfig:
  - name: NodeResourcesFit
    args:
      scoringStrategy:
        type: MostAllocated
        resources:
        - name: cpu
          weight: 1
        - name: memory
          weight: 1
"""

KIND_CONFIG = f"""kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
name: {CLUSTER}
nodes:
- role: control-plane
- role: worker
- role: worker
- role: worker
"""


# =============================================================================
# Pure helpers (unit-tested in tests/test_phase3_env.py)
# =============================================================================
_BIN = {"Ki": 2 ** 10, "Mi": 2 ** 20, "Gi": 2 ** 30, "Ti": 2 ** 40}
_DEC = {"k": 10 ** 3, "K": 10 ** 3, "M": 10 ** 6, "G": 10 ** 9, "T": 10 ** 12}


def cpu_millicores(q: Any) -> int:
    """Kubernetes CPU quantity -> millicores ('4' -> 4000, '100m' -> 100, '2.5' -> 2500)."""
    s = str(q).strip()
    if s.endswith("m"):
        return int(round(float(s[:-1])))
    return int(round(float(s) * 1000))


def mem_bytes(q: Any) -> int:
    """Kubernetes memory quantity -> bytes ('50Mi', '16314920Ki', '1G', '128974848')."""
    s = str(q).strip()
    m = re.fullmatch(r"([0-9.eE+-]+)([A-Za-z]*)", s)
    if not m:
        raise ValueError(f"bad memory quantity: {q!r}")
    num, suf = float(m.group(1)), m.group(2)
    if suf in _BIN:
        return int(round(num * _BIN[suf]))
    if suf in _DEC:
        return int(round(num * _DEC[suf]))
    if suf == "":
        return int(round(num))
    raise ValueError(f"unknown memory suffix in {q!r}")


def scaled_targets(scale: float = DEFAULT_SCALE) -> dict[str, dict[str, int]]:
    """Free CPU (millicores) and memory (MiB) each worker must offer: emulator size / scale."""
    emu = K8sMultiNodeEmulator()
    out = {}
    for name, node in emu.nodes.items():
        if name.startswith("worker-"):
            out[name] = {"cpu_m": int(round(node.cpu_capacity * 1000 / scale)),
                         "mem_mi": int(round(node.mem_capacity / scale))}
    return out


def pod_requests(pod: dict[str, Any]) -> tuple[int, int]:
    """Effective (cpu millicores, memory bytes) the scheduler counts for a pod:
    max(sum of containers, largest init container) + pod overhead."""
    def req(c: dict[str, Any]) -> tuple[int, int]:
        r = (c.get("resources") or {}).get("requests") or {}
        return cpu_millicores(r.get("cpu", 0)), mem_bytes(r.get("memory", 0))

    spec = pod.get("spec", {})
    cs = [req(c) for c in spec.get("containers", [])]
    ics = [req(c) for c in spec.get("initContainers", [])]
    cpu = max(sum(c for c, _ in cs), max((c for c, _ in ics), default=0))
    mem = max(sum(m for _, m in cs), max((m for _, m in ics), default=0))
    ov = spec.get("overhead") or {}
    return cpu + cpu_millicores(ov.get("cpu", 0)), mem + mem_bytes(ov.get("memory", 0))


def set_system_reserved(config_yaml: str, cpu_m: int, mem_mi: int) -> str:
    """Replace (or add) the top-level systemReserved block of a KubeletConfiguration file."""
    lines = config_yaml.splitlines()
    kept: list[str] = []
    skipping = False
    for line in lines:
        if line.startswith("systemReserved:"):
            skipping = True
            continue
        if skipping and (line.startswith((" ", "\t")) or line.strip() == ""):
            continue
        skipping = False
        kept.append(line)
    kept += ["systemReserved:", f"  cpu: {cpu_m}m", f"  memory: {mem_mi}Mi"]
    return "\n".join(kept) + "\n"


def patch_scheduler_manifest(manifest_yaml: str) -> str:
    """Make the kube-scheduler static pod read SCHED_CONFIG_PATH (idempotent).
    --kubeconfig and --leader-elect move into the config file, so those flags are removed."""
    import yaml
    doc = yaml.safe_load(manifest_yaml)
    spec = doc["spec"]
    c = spec["containers"][0]
    cmd = [a for a in c["command"] if not a.startswith(("--kubeconfig=", "--leader-elect=", "--config="))]
    cmd.append(f"--config={SCHED_CONFIG_PATH}")
    c["command"] = cmd
    vol = {"name": "guardedge-scheduler-config", "hostPath": {"path": SCHED_CONFIG_PATH, "type": "File"}}
    mnt = {"name": "guardedge-scheduler-config", "mountPath": SCHED_CONFIG_PATH, "readOnly": True}
    spec["volumes"] = [v for v in spec.get("volumes", []) if v.get("name") != vol["name"]] + [vol]
    c["volumeMounts"] = [m for m in c.get("volumeMounts", []) if m.get("name") != mnt["name"]] + [mnt]
    return yaml.safe_dump(doc, sort_keys=False)


# =============================================================================
# Cluster access
# =============================================================================
def run(cmd: list[str], input_text: Optional[str] = None, check: bool = True) -> str:
    res = subprocess.run(cmd, input=input_text, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise SystemExit(f"command failed: {' '.join(cmd)}\n{res.stderr.strip()}")
    return res.stdout


def kubectl_json(*args: str) -> dict[str, Any]:
    return json.loads(run(["kubectl", "--context", f"kind-{CLUSTER}", *args, "-o", "json"]))


def kubectl(*args: str, input_text: Optional[str] = None, check: bool = True) -> str:
    return run(["kubectl", "--context", f"kind-{CLUSTER}", *args], input_text=input_text, check=check)


def worker_nodes() -> dict[str, str]:
    """emulator name (worker-1..3) -> kind node name, in kind's creation order."""
    nodes = kubectl_json("get", "nodes")["items"]
    labelled = {n["metadata"]["labels"].get(LABEL): n["metadata"]["name"] for n in nodes}
    if all(f"worker-{i}" in labelled for i in (1, 2, 3)):
        return {f"worker-{i}": labelled[f"worker-{i}"] for i in (1, 2, 3)}
    kind_workers = sorted((n["metadata"]["name"] for n in nodes
                           if CP_TAINT not in n["metadata"]["labels"]),
                          key=lambda s: (len(s), s))  # guardedge-worker, -worker2, -worker3
    return {f"worker-{i + 1}": name for i, name in enumerate(kind_workers)}


def node_status(name: str) -> dict[str, Any]:
    n = kubectl_json("get", "node", name)
    st = n["status"]
    return {
        "capacity_cpu_m": cpu_millicores(st["capacity"]["cpu"]),
        "capacity_mem_b": mem_bytes(st["capacity"]["memory"]),
        "allocatable_cpu_m": cpu_millicores(st["allocatable"]["cpu"]),
        "allocatable_mem_b": mem_bytes(st["allocatable"]["memory"]),
        "taints": [t.get("key") for t in n["spec"].get("taints", []) or []],
    }


def system_requests(name: str) -> tuple[int, int, list[str]]:
    pods = kubectl_json("get", "pods", "-A", "--field-selector",
                        f"spec.nodeName={name},status.phase!=Succeeded,status.phase!=Failed")["items"]
    cpu = mem = 0
    names = []
    for p in pods:
        c, m = pod_requests(p)
        cpu, mem = cpu + c, mem + m
        names.append(f"{p['metadata']['namespace']}/{p['metadata']['name']}")
    return cpu, mem, names


def free_on(name: str) -> tuple[int, int]:
    st = node_status(name)
    c, m, _ = system_requests(name)
    return st["allocatable_cpu_m"] - c, st["allocatable_mem_b"] - m


def apply_reserved(node: str, cpu_m: int, mem_mi: int) -> None:
    cfg = run(["docker", "exec", node, "cat", KUBELET_CONFIG])
    run(["docker", "exec", "-i", node, "sh", "-c", f"cat > {KUBELET_CONFIG}"],
        input_text=set_system_reserved(cfg, cpu_m, mem_mi))
    run(["docker", "exec", node, "systemctl", "restart", "kubelet"])


def wait_allocatable(node: str, before: tuple[int, int], timeout: float = 120.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(3)
        try:
            ready = kubectl("wait", "--for=condition=Ready", f"node/{node}", "--timeout=5s", check=False)
            st = node_status(node)
        except SystemExit:
            continue
        if "condition met" in ready and (st["allocatable_cpu_m"], st["allocatable_mem_b"]) != before:
            return
    raise SystemExit(f"{node}: kubelet did not report the new allocatable within {timeout:.0f}s")


def scheduler_uses_config() -> bool:
    pods = kubectl_json("get", "pods", "-n", "kube-system", "-l", "component=kube-scheduler")["items"]
    if not pods:
        return False
    p = pods[0]
    cmd = p["spec"]["containers"][0].get("command", [])
    ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                for c in p.get("status", {}).get("conditions", []) or [])
    return f"--config={SCHED_CONFIG_PATH}" in cmd and ready


def configure_scheduler_profiles(timeout: float = 180.0) -> None:
    """Add the MostAllocated profile next to the default one (kube-scheduler restarts once)."""
    cp = f"{CLUSTER}-control-plane"
    run(["docker", "exec", "-i", cp, "sh", "-c", f"cat > {SCHED_CONFIG_PATH}"], input_text=SCHED_CONFIG)
    manifest = run(["docker", "exec", cp, "cat", SCHED_MANIFEST])
    tmp = "/etc/kubernetes/guardedge-kube-scheduler.tmp"  # same filesystem, outside the manifests folder
    run(["docker", "exec", "-i", cp, "sh", "-c", f"cat > {tmp} && mv {tmp} {SCHED_MANIFEST}"],
        input_text=patch_scheduler_manifest(manifest))
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(5)
        try:
            if scheduler_uses_config():
                return
        except SystemExit:
            pass
    raise SystemExit("kube-scheduler did not come back with the profile config; "
                     f"see: docker exec {cp} crictl logs $(docker exec {cp} crictl ps -q --name kube-scheduler)")


def delete_namespace_and_wait(ns: str, timeout: int = 180) -> None:
    """Delete a namespace and wait until it and its pods are gone, so their requests no longer count."""
    kubectl("delete", "namespace", ns, "--ignore-not-found", "--wait=true", f"--timeout={timeout}s", check=False)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not kubectl("get", "namespace", ns, "--ignore-not-found", "-o", "name", check=False).strip():
            return
        time.sleep(2)
    raise SystemExit(f"namespace {ns} was not removed within {timeout}s")


def pin_addons_to_control_plane() -> None:
    patch = json.dumps({"spec": {"template": {"spec": {
        "nodeSelector": {CP_TAINT: ""},
        "tolerations": [{"key": "CriticalAddonsOnly", "operator": "Exists"},
                        {"key": CP_TAINT, "operator": "Exists", "effect": "NoSchedule"}],
    }}}})
    for ns, dep in (("kube-system", "coredns"), ("local-path-storage", "local-path-provisioner")):
        if kubectl("get", "deployment", dep, "-n", ns, check=False).strip():
            kubectl("patch", "deployment", dep, "-n", ns, "--type", "merge", "-p", patch)
            kubectl("rollout", "status", f"deployment/{dep}", "-n", ns, "--timeout=180s")


# =============================================================================
# Commands
# =============================================================================
def cmd_up(scale: float, recreate: bool) -> None:
    existing = run(["kind", "get", "clusters"], check=False).split()
    if CLUSTER in existing:
        if not recreate:
            raise SystemExit(f"cluster '{CLUSTER}' exists; use --recreate or run 'down' first")
        run(["kind", "delete", "cluster", "--name", CLUSTER])
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cfg = OUT_DIR / "kind-config.yaml"
    cfg.write_text(KIND_CONFIG, encoding="utf-8")
    print(f"Creating kind cluster '{CLUSTER}' ({NODE_IMAGE.split('@')[0]}) ...")
    subprocess.run(["kind", "create", "cluster", "--config", str(cfg), "--image", NODE_IMAGE, "--wait", "300s"],
                   check=True)

    workers = worker_nodes()
    for emu_name, kind_name in workers.items():
        kubectl("label", "node", kind_name, f"{LABEL}={emu_name}", "--overwrite")
    print("Moving CoreDNS and the local-path provisioner to the control-plane ...")
    pin_addons_to_control_plane()
    print(f"Adding the scheduler profile '{MOST_PROFILE}' (MostAllocated) next to the default one ...")
    configure_scheduler_profiles()

    targets = scaled_targets(scale)
    for emu_name, node in workers.items():
        t = targets[emu_name]
        for attempt in (1, 2, 3):
            st = node_status(node)
            sys_cpu, sys_mem, _ = system_requests(node)
            free_cpu, free_mem = st["allocatable_cpu_m"] - sys_cpu, st["allocatable_mem_b"] - sys_mem
            d_cpu = free_cpu - t["cpu_m"]
            d_mem_mi = int(round((free_mem - t["mem_mi"] * 2 ** 20) / 2 ** 20))
            if d_cpu == 0 and d_mem_mi == 0:
                break
            reserved_now = _current_reserved(node)
            new_cpu = reserved_now[0] + d_cpu
            new_mem = reserved_now[1] + d_mem_mi
            if new_cpu < 0 or new_mem < 0:
                raise SystemExit(f"{node}: the machine is too small for scale {scale} "
                                 f"(would need negative reserved resources)")
            print(f"  {emu_name} ({node}): systemReserved cpu={new_cpu}m memory={new_mem}Mi (pass {attempt})")
            apply_reserved(node, new_cpu, new_mem)
            wait_allocatable(node, (st["allocatable_cpu_m"], st["allocatable_mem_b"]))
    cmd_check(scale)


def _current_reserved(node: str) -> tuple[int, int]:
    cfg = run(["docker", "exec", node, "cat", KUBELET_CONFIG])
    m = re.search(r"^systemReserved:\n  cpu: (\d+)m\n  memory: (\d+)Mi", cfg, re.MULTILINE)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def cmd_check(scale: float) -> bool:
    targets = scaled_targets(scale)
    rows, ok_all = [], True
    print(f"\nScale 1/{scale:g}. Free = allocatable - requests of Kubernetes' own pods on the node.")
    print(f"{'node':9} {'kind node':20} {'free CPU':>9} {'target':>7} {'free MiB':>9} {'target':>7}  result")
    for emu_name, node in worker_nodes().items():
        st = node_status(node)
        sys_cpu, sys_mem, sys_pods = system_requests(node)
        free_cpu = st["allocatable_cpu_m"] - sys_cpu
        free_mem_mi = (st["allocatable_mem_b"] - sys_mem) / 2 ** 20
        t = targets[emu_name]
        ok = free_cpu == t["cpu_m"] and abs(free_mem_mi - t["mem_mi"]) < 1.0
        ok_all &= ok
        print(f"{emu_name:9} {node:20} {free_cpu:>8}m {t['cpu_m']:>6}m {free_mem_mi:>9.1f} {t['mem_mi']:>7}  "
              f"{'OK' if ok else 'MISMATCH'}")
        rows.append({"emulator_node": emu_name, "kind_node": node, **st,
                     "system_pods": sys_pods, "system_cpu_m": sys_cpu, "system_mem_b": sys_mem,
                     "free_cpu_m": free_cpu, "free_mem_mi": round(free_mem_mi, 3),
                     "target_cpu_m": t["cpu_m"], "target_mem_mi": t["mem_mi"], "ok": ok})
    cp = [n["metadata"]["name"] for n in kubectl_json("get", "nodes")["items"]
          if CP_TAINT in n["metadata"]["labels"]]
    cp_taints = node_status(cp[0])["taints"] if cp else []
    print(f"control-plane {cp[0] if cp else '?'}: taints {cp_taints}")
    profiles_ok = scheduler_uses_config()
    ok_all &= profiles_ok
    print(f"scheduler profiles default-scheduler + {MOST_PROFILE}: {'OK' if profiles_ok else 'MISSING (run up --recreate)'}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    info = {"cluster": CLUSTER, "node_image": NODE_IMAGE, "scale": scale, "workers": rows,
            "control_plane_taints": cp_taints, "scheduler_profiles": ["default-scheduler", MOST_PROFILE],
            "scheduler_profiles_ok": profiles_ok, "scheduler_config": SCHED_CONFIG, "kubectl_client": run(["kubectl", "version", "--client"]).strip(),
            "kind": run(["kind", "version"]).strip(), "all_ok": ok_all}
    (OUT_DIR / "cluster_check.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(f"\n{'ALL WORKERS MATCH THE TARGETS' if ok_all else 'SOME WORKERS DO NOT MATCH'} "
          f"(details: {OUT_DIR.relative_to(PROJECT_ROOT)}/cluster_check.json)")
    return ok_all


def _pod(name: str, node_label: str, cpu_m: int, mem_mi: int,
         scheduler: str = "default-scheduler") -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name, "namespace": SMOKE_NS},
            "spec": {"schedulerName": scheduler, "nodeSelector": {LABEL: node_label},
                     "terminationGracePeriodSeconds": 0,
                     "containers": [{"name": "pause", "image": PAUSE_IMAGE,
                                     "resources": {"requests": {"cpu": f"{cpu_m}m", "memory": f"{mem_mi}Mi"}}}]}}


def _wait_pod(name: str, timeout: float = 120.0) -> tuple[str, str]:
    """-> ("scheduled", node) or ("unschedulable", message)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        p = kubectl_json("get", "pod", name, "-n", SMOKE_NS)
        if p["spec"].get("nodeName"):
            return "scheduled", p["spec"]["nodeName"]
        for c in p.get("status", {}).get("conditions", []) or []:
            if c.get("type") == "PodScheduled" and c.get("reason") == "Unschedulable":
                return "unschedulable", c.get("message", "")
        time.sleep(2)
    return "timeout", ""


def cmd_smoke() -> bool:
    """On worker-2: a pod requesting exactly the free CPU must be scheduled; then a pod asking for
    1 millicore must be refused (Insufficient cpu). Same for memory on worker-3."""
    workers = worker_nodes()
    kubectl("create", "namespace", SMOKE_NS, check=False)
    ok = True
    try:
        for emu, resource in (("worker-2", "cpu"), ("worker-3", "memory")):
            node = workers[emu]
            free_cpu, free_mem = free_on(node)
            free_mem_mi = free_mem // 2 ** 20
            fill = _pod(f"fill-{emu}", emu, free_cpu if resource == "cpu" else 1,
                        free_mem_mi if resource == "memory" else 1)
            kubectl("apply", "-f", "-", input_text=json.dumps(fill))
            r1 = _wait_pod(f"fill-{emu}")
            extra = _pod(f"extra-{emu}", emu, 1, 1)  # 1m CPU + 1Mi memory: no longer fits
            kubectl("apply", "-f", "-", input_text=json.dumps(extra))
            r2 = _wait_pod(f"extra-{emu}")
            good = r1 == ("scheduled", node) and r2[0] == "unschedulable" and f"Insufficient {resource}" in r2[1]
            ok &= good
            print(f"{emu}: fill {resource} -> {r1[0]}; then +1 -> {r2[0]} "
                  f"({r2[1][:80]}) {'OK' if good else 'UNEXPECTED'}")
        kubectl("apply", "-f", "-", input_text=json.dumps(_pod("most-profile", "worker-1", 1, 1, MOST_PROFILE)))
        r3 = _wait_pod("most-profile")
        good = r3 == ("scheduled", workers["worker-1"])
        ok &= good
        print(f"worker-1: pod for scheduler '{MOST_PROFILE}' -> {r3[0]} {'OK' if good else 'UNEXPECTED'}")
    finally:
        delete_namespace_and_wait(SMOKE_NS)
    print("SMOKE TEST PASSED" if ok else "SMOKE TEST FAILED")
    return ok


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["up", "check", "smoke", "down"])
    ap.add_argument("--scale", type=float, default=DEFAULT_SCALE, help="divide emulator node sizes by this")
    ap.add_argument("--recreate", action="store_true", help="delete an existing cluster first (up)")
    a = ap.parse_args()
    if a.command == "up":
        cmd_up(a.scale, a.recreate)
    elif a.command == "check":
        sys.exit(0 if cmd_check(a.scale) else 1)
    elif a.command == "smoke":
        sys.exit(0 if cmd_smoke() else 1)
    else:
        run(["kind", "delete", "cluster", "--name", CLUSTER])
        print(f"deleted cluster '{CLUSTER}'")


if __name__ == "__main__":
    main()
