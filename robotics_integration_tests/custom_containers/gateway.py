"""The single entry point for browsers, standing in for the cluster's ingress gateway.

In the deployed environments users reach one Istio gateway, which terminates TLS and
routes by hostname and path; see k8s_kustomize/bootstrap/platform/resources/gateway-api
in equinor/robotics-infrastructure. Istio's gateway is Envoy, so this runs Envoy with
the same routes written out statically.
"""

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

import requests
from docker.models.networks import Network
from requests.adapters import HTTPAdapter

from robotics_integration_tests.custom_containers.stream_logging_docker_container import (
    StreamLoggingDockerContainer,
)
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.certificates import (
    CertificateAuthority,
    ServerCertificate,
)

HTTPS_PORT = 443

_CONFIG_MOUNT = "/etc/armada-gateway"
_CA_MOUNT = "/etc/armada/ca.pem"


class _GatewayAdapter(HTTPAdapter):
    """Connects to the gateway's mapped port while speaking TLS for the public hostname.

    The test process stands outside the Docker network like a browser does, but has
    no DNS for the gateway's hostnames.
    """

    def __init__(self, address: str) -> None:
        super().__init__()
        self._address = address

    def send(
        self, request: requests.PreparedRequest, **kwargs: Any
    ) -> requests.Response:
        url = urlsplit(request.url)
        self.poolmanager.connection_pool_kw["server_hostname"] = url.hostname
        self.poolmanager.connection_pool_kw["assert_hostname"] = url.hostname
        request.headers["Host"] = url.hostname
        request.url = urlunsplit(url._replace(netloc=self._address))
        return super().send(request, **kwargs)


class Gateway:
    def __init__(
        self,
        container: StreamLoggingDockerContainer,
        hostnames: List[str],
        server_certificate: ServerCertificate,
        ca_certificate_file: Path,
    ) -> None:
        self.container = container
        self.hostnames = hostnames
        self.server_certificate = server_certificate
        self.ca_certificate_file = ca_certificate_file

    @property
    def host_port(self) -> int:
        return int(self.container.get_exposed_port(HTTPS_PORT))

    @property
    def flotilla_url(self) -> str:
        return f"https://{settings.FLOTILLA_HOSTNAME}"

    @property
    def flotilla_backend_url(self) -> str:
        return f"{self.flotilla_url}/api"

    def request(
        self, method: str, url: str, token: Optional[str] = None, timeout: int = 30
    ) -> requests.Response:
        """Send a request to one of the gateway's public URLs, as an outside caller."""
        headers: Dict[str, str] = {"Authorization": f"Bearer {token}"} if token else {}
        with requests.Session() as session:
            session.mount("https://", _GatewayAdapter(f"127.0.0.1:{self.host_port}"))
            return session.request(
                method,
                url,
                headers=headers,
                timeout=timeout,
                verify=str(self.ca_certificate_file),
                # A redirect would be followed to the mapped port's address,
                # which the gateway serves nothing for.
                allow_redirects=False,
            )

    def wait_until_ready(self, timeout: int = 60) -> None:
        """Block until the identity provider answers through the gateway."""
        url = f"{settings.ISSUER_URL}/.well-known/openid-configuration"
        deadline = time.monotonic() + timeout
        last_error: Exception | str | None = None
        while time.monotonic() < deadline:
            try:
                response = self.request("GET", url, timeout=5)
                if response.ok:
                    return
                last_error = f"{response.status_code} from {url}"
            except requests.RequestException as error:
                last_error = error
            time.sleep(0.5)
        raise TimeoutError(
            f"gateway did not become ready within {timeout}s: {last_error}"
        )


def trust_gateway_certificate(
    container: StreamLoggingDockerContainer, ca_certificate_file: Path
) -> StreamLoggingDockerContainer:
    """Make a service trust the authority that signed the gateway's certificate.

    OpenSSL reads SSL_CERT_FILE, and .NET and Python's ssl both follow it.
    """
    return container.with_volume_mapping(
        str(ca_certificate_file), _CA_MOUNT, "ro"
    ).with_env("SSL_CERT_FILE", _CA_MOUNT)


def _cluster(name: str, host: str, port: int) -> Dict:
    return {
        "name": name,
        "type": "STRICT_DNS",
        "connect_timeout": "5s",
        # Upstreams start after the gateway, so their names resolve late.
        "dns_refresh_rate": "1s",
        "load_assignment": {
            "cluster_name": name,
            "endpoints": [
                {
                    "lb_endpoints": [
                        {
                            "endpoint": {
                                "address": {
                                    "socket_address": {
                                        "address": host,
                                        "port_value": port,
                                    }
                                }
                            }
                        }
                    ]
                }
            ],
        },
    }


def _virtual_host(hostname: str, routes: List[Dict]) -> Dict:
    return {"name": hostname, "domains": [hostname], "routes": routes}


def _route_to(cluster: str) -> Dict:
    # No timeout: SignalR holds its requests open.
    return {"cluster": cluster, "timeout": "0s"}


def _http_connection_manager(name: str, virtual_hosts: List[Dict]) -> Dict:
    return {
        "name": "envoy.filters.network.http_connection_manager",
        "typed_config": {
            "@type": "type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager",
            "stat_prefix": name,
            "use_remote_address": True,
            "upgrade_configs": [{"upgrade_type": "websocket"}],
            "route_config": {"name": name, "virtual_hosts": virtual_hosts},
            "http_filters": [
                {
                    "name": "envoy.filters.http.router",
                    "typed_config": {
                        "@type": "type.googleapis.com/envoy.extensions.filters.http.router.v3.Router"
                    },
                }
            ],
        },
    }


def _listener(name: str, port: int, filter_chain: Dict) -> Dict:
    return {
        "name": name,
        "address": {"socket_address": {"address": "0.0.0.0", "port_value": port}},
        "filter_chains": [filter_chain],
    }


def envoy_configuration() -> Dict:
    """The routes of the deployed gateway, plus one to the identity provider.

    Entra ID is a public service in the deployed environments; here Keycloak takes
    its place behind the same gateway, so that browsers and services reach it by
    one public HTTPS URL.
    """
    virtual_hosts: List[Dict] = [
        _virtual_host(
            settings.FLOTILLA_HOSTNAME,
            [
                # httproute-flotilla-backend.yaml: PathPrefix /api, rewritten to /.
                {
                    "match": {"path_separated_prefix": "/api"},
                    "route": {
                        **_route_to("flotilla_backend"),
                        "regex_rewrite": {
                            "pattern": {"regex": "^/api/?"},
                            "substitution": "/",
                        },
                    },
                },
                # httproute-flotilla-frontend.yaml
                {"match": {"prefix": "/"}, "route": _route_to("flotilla_frontend")},
            ],
        ),
        # httproute-sara.yaml
        _virtual_host(
            settings.SARA_HOSTNAME,
            [{"match": {"prefix": "/"}, "route": _route_to("sara")}],
        ),
        _virtual_host(
            settings.LOGIN_HOSTNAME,
            [{"match": {"prefix": "/"}, "route": _route_to("keycloak")}],
        ),
    ]

    return {
        "static_resources": {
            "listeners": [
                _listener(
                    "https",
                    HTTPS_PORT,
                    {
                        "filters": [_http_connection_manager("https", virtual_hosts)],
                        "transport_socket": {
                            "name": "envoy.transport_sockets.tls",
                            "typed_config": {
                                "@type": "type.googleapis.com/envoy.extensions.transport_sockets.tls.v3.DownstreamTlsContext",
                                "common_tls_context": {
                                    "alpn_protocols": ["h2", "http/1.1"],
                                    "tls_certificates": [
                                        {
                                            "certificate_chain": {
                                                "filename": f"{_CONFIG_MOUNT}/tls.crt"
                                            },
                                            "private_key": {
                                                "filename": f"{_CONFIG_MOUNT}/tls.key"
                                            },
                                        }
                                    ],
                                },
                            },
                        },
                    },
                ),
            ],
            "clusters": [
                _cluster(
                    "flotilla_frontend",
                    settings.FLOTILLA_FRONTEND_ALIAS,
                    settings.FLOTILLA_FRONTEND_PORT,
                ),
                _cluster(
                    "flotilla_backend",
                    settings.FLOTILLA_BACKEND_ALIAS,
                    settings.FLOTILLA_BACKEND_PORT,
                ),
                _cluster("sara", settings.SARA_ALIAS, settings.SARA_PORT),
                _cluster("keycloak", settings.KEYCLOAK_ALIAS, settings.KEYCLOAK_PORT),
            ],
        }
    }


def create_gateway_container(
    network: Network,
    certificate_authority: CertificateAuthority,
    ca_certificate_file: Path,
    configuration_directory: Path,
    name: str = "gateway",
    test_id: str = "",
) -> tuple[StreamLoggingDockerContainer, Gateway]:
    """Start Envoy under the public hostnames, so that services reach it by them too."""
    hostnames = [
        settings.FLOTILLA_HOSTNAME,
        settings.SARA_HOSTNAME,
        settings.LOGIN_HOSTNAME,
    ]
    server = certificate_authority.issue_server_certificate(hostnames)

    configuration_directory.mkdir(parents=True, exist_ok=True)
    (configuration_directory / "envoy.json").write_text(
        json.dumps(envoy_configuration(), indent=2)
    )
    (configuration_directory / "tls.crt").write_text(server.certificate)
    (configuration_directory / "tls.key").write_text(server.key)

    container: StreamLoggingDockerContainer = (
        StreamLoggingDockerContainer(image=settings.GATEWAY_IMAGE)
        .with_name(f"{name}-{test_id}")
        .with_exposed_ports(HTTPS_PORT)
        .with_network(network)
        .with_network_aliases(*hostnames)
        .with_volume_mapping(str(configuration_directory), _CONFIG_MOUNT, "ro")
        .with_command(f"-c {_CONFIG_MOUNT}/envoy.json --log-level warn")
    )

    return container, Gateway(
        container=container,
        hostnames=hostnames,
        server_certificate=server,
        ca_certificate_file=ca_certificate_file,
    )
