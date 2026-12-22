"""Local Kubernetes for the ``integration`` tier: pinned kind + kubectl, CRDs and RBAC applied declaratively."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from gap17_sandbox.errors import ConfigError, OperationError
from gap17_sandbox.logs import JsonLogger

KIND_VERSION: Final = "v0.33.0"
KUBECTL_VERSION: Final = "v1.35.8"  # matches the default kindest/node image
# Published checksums (kind GitHub release *.sha256sum, dl.k8s.io *.sha256), pinned here (binding rule 11).
_SHA256: Final[dict[tuple[str, str], str]] = {
    ("kind", "amd64"): "aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d",
    ("kind", "arm64"): "20022bee6cfcd5086cb7234d218e3454e6090022f2a8f55d1fa7fcf42c3867a2",
    ("kubectl", "amd64"): "874d5e72dbb819f43cff16bcd1e4f8bac5b7f2361fe1e55049b0a6c676fb0cbf",
    ("kubectl", "arm64"): "cc749967b62f4422260bc9c0aa7a7c55f45175ae38cb8d95767b5d2b7e04c1fd",
}
_URLS: Final[dict[str, str]] = {
    "kind": f"https://github.com/kubernetes-sigs/kind/releases/download/{KIND_VERSION}/kind-linux-{{arch}}",
    "kubectl": f"https://dl.k8s.io/release/{KUBECTL_VERSION}/bin/linux/{{arch}}/kubectl",
}

CRD_FILES: Final = (
    "deploy/crds/crgpreregistrations.capacity.acrme.io.yaml",
    "deploy/crds/crgpreregistrationoperatorconfigs.capacity.acrme.io.yaml",
    "deploy/kopf/kopfpeering-crd.yaml",
)
RBAC_FILES: Final = (
    "deploy/rbac/namespace-and-serviceaccounts.yaml",
    "deploy/rbac/roles.yaml",
    "deploy/rbac/bindings.yaml",
)
SAMPLES_DIR: Final = "deploy/samples"


@dataclass(frozen=True)
class Proc:
    returncode: int
    stdout: str
    stderr: str


class Runner(Protocol):
    def run(self, argv: Sequence[str], *, env: Mapping[str, str] | None = None, timeout: float = 600) -> Proc: ...


class SubprocessRunner:
    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd

    def run(self, argv: Sequence[str], *, env: Mapping[str, str] | None = None, timeout: float = 600) -> Proc:
        merged = {**os.environ, **(env or {})}
        try:
            done = subprocess.run(  # noqa: S603 - argv built from resolved binaries, never a shell
                list(argv), cwd=self.cwd, env=merged, capture_output=True, text=True, timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired as exc:
            return Proc(124, str(exc.stdout or ""), f"timed out after {timeout}s")
        except FileNotFoundError as exc:
            return Proc(127, "", str(exc))
        return Proc(done.returncode, done.stdout, done.stderr)


def _arch() -> str:
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        return "amd64"
    if machine in {"aarch64", "arm64"}:
        return "arm64"
    raise ConfigError(f"unsupported CPU architecture for tool download: {machine}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def install_tool(name: str, tools_dir: Path, log: JsonLogger) -> Path:
    """Download a pinned binary into ``tools_dir`` and verify its SHA-256 (Linux only). Idempotent."""
    if platform.system() != "Linux":
        raise ConfigError(f"automatic {name} install supports Linux only; install it manually and re-run")
    arch = _arch()
    expected = _SHA256[(name, arch)]
    target = tools_dir / name
    if target.is_file() and sha256_file(target) == expected:
        return target
    tools_dir.mkdir(parents=True, exist_ok=True)
    url = _URLS[name].format(arch=arch)
    tmp = target.with_suffix(".download")
    log.info("tool.download", tool=name, url=url)
    with urllib.request.urlopen(url, timeout=120) as response, tmp.open("wb") as out:  # noqa: S310 - fixed https URL
        shutil.copyfileobj(response, out)
    actual = sha256_file(tmp)
    if actual != expected:
        tmp.unlink(missing_ok=True)
        raise OperationError(f"{name} checksum mismatch: expected {expected}, got {actual}")
    tmp.chmod(0o755)
    os.replace(tmp, target)
    return target


def resolve_tool(name: str, tools_dir: Path, *, install: bool, log: JsonLogger) -> Path:
    cached = tools_dir / name
    if cached.is_file() and os.access(cached, os.X_OK):
        return cached
    found = shutil.which(name)
    if found:
        return Path(found)
    if install:
        return install_tool(name, tools_dir, log)
    raise ConfigError(f"{name} not found on PATH; install it or set [kubernetes] install_tools = true")


@dataclass
class KindCluster:
    """One kind cluster per run. Every command is idempotent (create skips when the cluster exists)."""

    name: str
    node_image: str
    kubeconfig: Path
    kind: Path
    kubectl: Path
    runner: Runner
    log: JsonLogger
    evidence_dir: Path

    def _check(self, proc: Proc, what: str) -> Proc:
        if proc.returncode != 0:
            raise OperationError(f"{what} failed (exit {proc.returncode}): {proc.stderr.strip()[:800]}")
        return proc

    def _kubectl(self, *args: str, timeout: float = 120) -> Proc:
        return self.runner.run([str(self.kubectl), "--kubeconfig", str(self.kubeconfig), *args], timeout=timeout)

    def _evidence(self, name: str, proc: Proc) -> None:
        text = f"$ exit={proc.returncode}\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}\n"
        (self.evidence_dir / name).write_text(text, "utf-8")

    def exists(self) -> bool:
        proc = self.runner.run([str(self.kind), "get", "clusters"], timeout=60)
        return proc.returncode == 0 and self.name in proc.stdout.split()

    def create(self) -> bool:
        """Returns ``True`` if this call created the cluster, ``False`` if it already existed."""
        if self.exists():
            self.runner.run(
                [str(self.kind), "export", "kubeconfig", "--name", self.name, "--kubeconfig", str(self.kubeconfig)]
            )
            return False
        proc = self.runner.run(
            [
                str(self.kind),
                "create",
                "cluster",
                "--name",
                self.name,
                "--image",
                self.node_image,
                "--kubeconfig",
                str(self.kubeconfig),
                "--wait",
                "180s",
            ],
            timeout=900,
        )
        self._evidence("kind-create.txt", proc)
        self._check(proc, "kind create cluster")
        return True

    def install_manifests(self, repo: Path) -> None:
        crds = [arg for f in CRD_FILES for arg in ("-f", str(repo / f))]
        self._evidence("apply-crds.txt", self._check(self._kubectl("apply", "--server-side", *crds), "apply CRDs"))
        wait = self._kubectl("wait", "--for=condition=Established", "crd", "--all", "--timeout=120s", timeout=180)
        self._check(wait, "wait for CRDs")
        rbac = [arg for f in RBAC_FILES for arg in ("-f", str(repo / f))]
        self._evidence("apply-rbac.txt", self._check(self._kubectl("apply", "--server-side", *rbac), "apply RBAC"))

    def collect_evidence(self, repo: Path) -> dict[str, int]:
        """Read-only snapshots plus a server-side dry run of the samples; returns exit codes per probe."""
        probes = {
            "kubectl-version.json": self._kubectl("version", "-o", "json"),
            "crds.txt": self._kubectl("get", "crd", "-o", "wide"),
            "api-resources.txt": self._kubectl("api-resources", "--api-group=capacity.acrme.io", "-o", "wide"),
            "samples-dry-run-server.txt": self._kubectl("apply", "--dry-run=server", "-f", str(repo / SAMPLES_DIR)),
        }
        for name, proc in probes.items():
            self._evidence(name, proc)
        return {name: proc.returncode for name, proc in probes.items()}

    def delete(self) -> bool:
        """Delete the cluster; ``True`` when it is gone afterwards (verified)."""
        proc = self.runner.run([str(self.kind), "delete", "cluster", "--name", self.name], timeout=300)
        self.log.info("kind.delete", cluster=self.name, exit=proc.returncode)
        return not self.exists()


def preflight_docker(runner: Runner) -> None:
    docker = shutil.which("docker")
    if docker is None:
        raise ConfigError("docker not found on PATH (kind needs a container runtime)")
    proc = runner.run([docker, "info", "--format", "{{.ServerVersion}}"], timeout=60)
    if proc.returncode != 0:
        raise ConfigError(f"docker daemon not reachable: {proc.stderr.strip()[:300]}")
