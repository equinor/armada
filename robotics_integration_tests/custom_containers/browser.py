"""The machine a user sits at: a browser in a container of its own.

Users are outside the cluster in the deployed environments, so the container is on
a network it shares with the gateway and nothing else. The public hostnames resolve
to the gateway there, on the port they have when deployed, and no service can be
reached around it. The test process drives the browser over Playwright's websocket.
"""

import json
import secrets
import time
from pathlib import Path

import playwright
from playwright.sync_api import Browser, BrowserType
from playwright.sync_api import Error as PlaywrightError
from testcontainers.core.network import Network

from robotics_integration_tests.custom_containers.gateway import Gateway
from robotics_integration_tests.custom_containers.image_builder import build_image_once
from robotics_integration_tests.custom_containers.stream_logging_docker_container import (
    StreamLoggingDockerContainer,
)

SERVER_PORT = 3000

_IMAGE_DIR = Path(__file__).resolve().parent.parent / "custom_images" / "browser"
_CONFIG_MOUNT = "/etc/armada-browser"
# Microsoft distributes Edge Stable for Linux on amd64 only.
_PLATFORM = "linux/amd64"

# A user's machine does not share its processors with the cluster, but this one
# shares them with every stack of the run. Where those saturate Docker, as nine
# emulated stacks do on Apple Silicon, a click took 1.4 seconds at the default
# weight of 1024 and missed what the tests time it against; at this weight it
# took 0.16. The browser itself uses a few percent of one processor.
_CPU_SHARES = 16384


def playwright_server_version() -> str:
    """The version of the driver in the Python package, which the server must match.

    It is not the version of the Python package, which can differ in its last number.
    """
    package = Path(playwright.__file__).parent / "driver" / "package" / "package.json"
    return json.loads(package.read_text())["version"]


class UserBrowser:
    def __init__(self, container: StreamLoggingDockerContainer, path: str) -> None:
        self.container = container
        self._path = path

    @property
    def ws_endpoint(self) -> str:
        port = self.container.get_exposed_port(SERVER_PORT)
        return f"ws://127.0.0.1:{port}/{self._path}"

    def connect(
        self, browser_type: BrowserType, timeout: int = 60, **kwargs
    ) -> Browser:
        """Connect once the server accepts it, which the mapped port alone does not tell."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                return browser_type.connect(self.ws_endpoint, **kwargs)
            except PlaywrightError as error:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"the browser did not accept a connection within {timeout}s: "
                        f"{error}"
                    ) from error
                time.sleep(0.5)


def create_browser_container(
    network: Network,
    gateway: Gateway,
    configuration_directory: Path,
    name: str = "browser",
    test_id: str = "",
) -> tuple[StreamLoggingDockerContainer, UserBrowser]:
    """Serve Microsoft Edge on `network`, which holds only it and the gateway."""
    version = playwright_server_version()
    image = build_image_once(
        path=str(_IMAGE_DIR),
        tag=f"armada-browser:{version}",
        buildargs={"PLAYWRIGHT_VERSION": version},
        platform=_PLATFORM,
    )

    # The mapped port is open to the host's network, and whoever connects drives
    # the browser of a signed-in user.
    path = secrets.token_urlsafe(16)
    configuration_directory.mkdir(parents=True, exist_ok=True)
    (configuration_directory / "launch.json").write_text(
        json.dumps(
            {
                "host": "0.0.0.0",
                "port": SERVER_PORT,
                "wsPath": f"/{path}",
                "channel": "msedge",
                "headless": True,
                # Chromium has no switch for trusting an extra authority, so the
                # gateway's certificate is accepted by its public key instead,
                # which accepts that certificate and no other.
                "args": [
                    (
                        "--ignore-certificate-errors-spki-list="
                        f"{gateway.server_certificate.public_key_fingerprint}"
                    )
                ],
            }
        )
    )

    container: StreamLoggingDockerContainer = (
        StreamLoggingDockerContainer(image=image)
        .with_name(f"{name}-{test_id}")
        .with_exposed_ports(SERVER_PORT)
        .with_network(network)
        .with_volume_mapping(str(configuration_directory), _CONFIG_MOUNT, "ro")
        # Chromium keeps pages in shared memory, of which a container has 64 MB
        # by default. The server is not written to run as process 1.
        .with_kwargs(
            platform=_PLATFORM, shm_size="1g", init=True, cpu_shares=_CPU_SHARES
        )
    )

    return container, UserBrowser(container=container, path=path)
