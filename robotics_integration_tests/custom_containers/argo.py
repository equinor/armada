import hashlib
import json
import platform
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import docker
import requests
from azure.storage.blob import (
    AccountSasPermissions,
    ResourceTypes,
    generate_account_sas,
)
from docker.models.containers import Container
from loguru import logger
from testcontainers.core.network import Network

from robotics_integration_tests.custom_containers.azurite import ArmadaStorage
from robotics_integration_tests.settings.settings import settings

ANON_ACCOUNT = "armadaanon"
VIS_ACCOUNT = "armadavis"
ANALYZER_DIR = Path(__file__).resolve().parents[1] / "custom_images/argo_analyzer"
TEMPLATES = {
    "anonymizer": "anonymizer-workflow-templates",
    "rain-drop": "rain-drop-detector-workflow-templates",
    "fencilla": "fencilla-workflow-templates",
}


def _address(container: Container, network: Network) -> str:
    container.reload()
    return container.attrs["NetworkSettings"]["Networks"][network.name]["IPAddress"]


def _run(*command: str, stdin: str | None = None, timeout: int = 90) -> str:
    result = subprocess.run(
        command,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            f"{' '.join(command)} failed:\n{result.stdout}{result.stderr}"
        )
    return result.stdout


def _latest_release(repository: str) -> str:
    # Resolve the tag once so every asset of a release comes from the same version.
    response = requests.head(
        f"https://github.com/{repository}/releases/latest", timeout=30
    )
    response.raise_for_status()
    tag = response.headers.get("Location", "").rpartition("/releases/tag/")[2]
    if not tag:
        raise RuntimeError(f"Could not resolve the latest release of {repository}")
    logger.info(f"Using {repository} {tag}")
    return tag


def _download_kind(destination: Path) -> None:
    os_name = platform.system().lower()
    arch = {"x86_64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine()
    )
    if os_name not in {"darwin", "linux"} or arch is None:
        raise RuntimeError(f"No kind fixture binary for {platform.platform()}")

    version = _latest_release("kubernetes-sigs/kind")
    url = f"https://github.com/kubernetes-sigs/kind/releases/download/{version}/kind-{os_name}-{arch}"
    checksum = requests.get(f"{url}.sha256sum", timeout=30)
    checksum.raise_for_status()
    binary = requests.get(url, timeout=60)
    binary.raise_for_status()
    if hashlib.sha256(binary.content).hexdigest() != checksum.text.split()[0]:
        raise RuntimeError(f"kind {version} download checksum does not match")
    destination.write_bytes(binary.content)
    destination.chmod(0o755)


@contextmanager
def create_argo_cluster(test_id: str, tmp_path: Path) -> Iterator[tuple[Path, str]]:
    if shutil.which("kubectl") is None:
        raise RuntimeError("The SARA Argo fixture requires kubectl on PATH")

    cluster = f"armada-sara-{test_id}"
    with TemporaryDirectory(dir=tmp_path) as directory:
        kind = Path(directory) / "kind"
        kubeconfig = Path(directory) / "kubeconfig"
        _download_kind(kind)
        argo_version = _latest_release("argoproj/argo-workflows")
        kubectl = ("kubectl", "--kubeconfig", str(kubeconfig))
        try:
            _run(
                str(kind),
                "create",
                "cluster",
                "--name",
                cluster,
                "--kubeconfig",
                str(kubeconfig),
                "--wait",
                "120s",
                timeout=240,
            )
            _run(*kubectl, "create", "namespace", "argo")
            _run(
                *kubectl,
                "-n",
                "argo",
                "apply",
                "--server-side",
                "-f",
                f"https://github.com/argoproj/argo-workflows/releases/download/{argo_version}/install.yaml",
            )
            # The tests only need the workflow controller, not the Argo UI.
            _run(
                *kubectl,
                "-n",
                "argo",
                "delete",
                "deployment/argo-server",
                "service/argo-server",
                "--ignore-not-found",
            )
            _run(
                *kubectl,
                "-n",
                "argo",
                "rollout",
                "status",
                "deployment/workflow-controller",
                "--timeout=180s",
                timeout=190,
            )
            yield kubeconfig, f"{cluster}-control-plane"
        finally:
            _run(
                str(kind),
                "delete",
                "cluster",
                "--name",
                cluster,
                "--kubeconfig",
                str(kubeconfig),
            )


class Argo:
    def __init__(self, kubeconfig: Path, namespace: str, sara_kubeconfig: Path) -> None:
        self.kubeconfig = kubeconfig
        self.namespace = namespace
        self.sara_kubeconfig = sara_kubeconfig

    def kubectl(self, *args: str, manifest: dict | None = None) -> str:
        return _run(
            "kubectl",
            "--kubeconfig",
            str(self.kubeconfig),
            "-n",
            self.namespace,
            *args,
            stdin=json.dumps(manifest) if manifest is not None else None,
        )

    def apply(self, *resources: dict) -> None:
        self.kubectl(
            "apply",
            "--server-side",
            "-f",
            "-",
            manifest={"apiVersion": "v1", "kind": "List", "items": resources},
        )

    def install_analyzer_templates(self) -> None:
        template_json = (ANALYZER_DIR / "workflow-template.json").read_text(
            encoding="utf-8"
        )
        source = (ANALYZER_DIR / "analyze.py").read_text(encoding="utf-8")
        for step, template in TEMPLATES.items():
            manifest = json.loads(template_json)
            manifest["metadata"] = {"name": template}
            (main,) = manifest["spec"]["templates"]
            script = main["script"]
            script["source"] = source
            script["env"].extend(
                [
                    {"name": "STEP", "value": step},
                    {"name": "RAW_ACCOUNT", "value": settings.AZURITE_ACCOUNT},
                ]
            )
            self.apply(manifest)

    def workflow(self, name: str) -> dict:
        return json.loads(self.kubectl("get", "workflow", name, "-o", "json"))


@contextmanager
def create_argo_environment(
    network: Network,
    storage: ArmadaStorage,
    test_id: str,
    tmp_path: Path,
    kubeconfig: Path,
    node_name: str,
) -> Iterator[Argo]:
    argo = Argo(
        kubeconfig,
        f"armada-{test_id}",
        tmp_path / "sara-kubeconfig",
    )
    with closing(docker.from_env()) as client:
        node = client.containers.get(node_name)
        bridge = client.networks.get(network.name)
        bridge.connect(node)
        try:
            argo.kubectl("create", "namespace", argo.namespace)
            try:
                _configure_namespace(argo, network, storage, node)
                argo.install_analyzer_templates()
                yield argo
            finally:
                try:
                    logger.info(
                        f"Argo status for {argo.namespace}:\n"
                        + argo.kubectl("get", "workflows,pods,events")
                    )
                finally:
                    argo.sara_kubeconfig.unlink(missing_ok=True)
                    argo.kubectl("delete", "namespace", argo.namespace, "--wait=false")
        finally:
            bridge.disconnect(node)


def _configure_namespace(
    argo: Argo, network: Network, storage: ArmadaStorage, node: Container
) -> None:
    argo.kubectl("apply", "--server-side", "-f", str(ANALYZER_DIR / "rbac.json"))
    config = json.loads(
        argo.kubectl("config", "view", "--minify", "--raw", "-o", "json")
    )
    cluster = config["clusters"][0]["cluster"]
    cluster["server"] = f"https://{_address(node, network)}:6443"
    cluster["tls-server-name"] = "kubernetes"
    config["users"][0]["user"] = {
        "token": argo.kubectl("create", "token", "armada").strip()
    }
    argo.sara_kubeconfig.write_text(json.dumps(config), encoding="utf-8")
    argo.sara_kubeconfig.chmod(0o644)

    endpoints = {}
    for location in storage.azurite_containers.values():
        address = _address(location.container.get_wrapped_container(), network)
        sas = generate_account_sas(
            account_name=location.account,
            account_key=settings.AZURITE_KEY,
            resource_types=ResourceTypes(object=True),
            permission=AccountSasPermissions(read=True, write=True),
            expiry=datetime.now(UTC) + timedelta(hours=1),
        )
        endpoints[location.account] = [
            f"http://{address}:10000/{location.account}",
            sas,
        ]
    argo.apply(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": "blobs"},
            "stringData": {"endpoints": json.dumps(endpoints)},
        }
    )
