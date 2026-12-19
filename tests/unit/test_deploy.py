"""The shipped deployment files: what the code needs from the platform is really there.

CI checks the manifests against the Kubernetes API schemas (kubeconform) and
runs the dev overlay on kind, but neither notices a missing writable folder
until a feature that needs one is used.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GATEWAY_IMAGE = "mcp-gateway"


def _pod_specs():
    for path in sorted((ROOT / "deploy" / "base").glob("*.yaml")):
        for doc in yaml.safe_load_all(path.read_text()):
            spec = (doc or {}).get("spec", {})
            pod = spec.get("template", {}).get("spec") or spec.get("jobTemplate", {}).get(
                "spec", {}
            ).get("template", {}).get("spec")
            if pod:
                yield f"{path.name}/{doc['metadata']['name']}", pod


def test_every_read_only_gateway_container_has_a_writable_tmp():
    """Audit finding 3 (#35): mTLS writes the client certificate to /tmp (src/mcpgw/tls.py).

    The pods run with ``readOnlyRootFilesystem``, so without a volume at /tmp
    ``tempfile`` finds no usable folder and every call to an mTLS server fails.
    """
    checked = []
    for where, pod in _pod_specs():
        memory_volumes = {
            v["name"] for v in pod.get("volumes", []) if v.get("emptyDir", {}).get("medium")
        }
        for container in pod.get("initContainers", []) + pod.get("containers", []):
            if container["image"] != GATEWAY_IMAGE:
                continue
            if not container.get("securityContext", {}).get("readOnlyRootFilesystem"):
                continue
            tmp = [m for m in container.get("volumeMounts", []) if m["mountPath"] == "/tmp"]
            assert tmp, f"{where} {container['name']}: no writable /tmp"
            assert not tmp[0].get("readOnly"), f"{where} {container['name']}: /tmp is read-only"
            assert tmp[0]["name"] in memory_volumes, f"{where}: /tmp isn't in memory"
            checked.append(f"{where}/{container['name']}")
    assert {"gateway.yaml/gateway/gateway", "control.yaml/control/control"} <= set(checked)


def test_compose_gateway_has_a_writable_tmp():
    """Audit finding 3 (#35): Docker, unlike Podman, adds no /tmp to a read-only container."""
    services = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]
    gateways = {
        name: service
        for name, service in services.items()
        if service.get("read_only") and "/mcp-gateway:" in service.get("image", "")
    }
    assert {"gateway", "gateway-2"} <= set(gateways)
    for name, service in gateways.items():
        assert "/tmp" in service.get("tmpfs", []), f"compose service {name}: no writable /tmp"
