from pathlib import Path

from docker.models.networks import Network

from robotics_integration_tests.custom_containers.gateway import (
    trust_gateway_certificate,
)
from robotics_integration_tests.custom_containers.keycloak import Keycloak
from robotics_integration_tests.custom_containers.stream_logging_docker_container import (
    StreamLoggingDockerContainer,
)
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.mqtt_credentials import MqttCredentials


class Sara:
    def __init__(
        self,
        sara: StreamLoggingDockerContainer,
        backend_url: str,
        name: str,
        port: int,
        alias: str,
    ) -> None:
        self.container: StreamLoggingDockerContainer = sara
        self.backend_url: str = backend_url
        self.name: str = name
        self.port: int = port
        self.alias: str = alias


def create_sara_container(
    network: Network,
    keycloak: Keycloak,
    ca_certificate_file: Path,
    database_connection_string: str,
    raw_storage_connection_string: str,
    mqtt_credentials: MqttCredentials,
    image: str = "ghcr.io/equinor/sara:latest",
    name: str = "sara",
    port: int = 8100,
    alias: str = "sara",
    test_id: str = "",
    analysis_storage: dict[str, tuple[str, str]] | None = None,
    argo: tuple[Path, str] | None = None,
) -> StreamLoggingDockerContainer:
    container: StreamLoggingDockerContainer = (
        StreamLoggingDockerContainer(image=image)
        .with_name(f"{name}-{test_id}")
        .with_exposed_ports(port)
        .with_network(network)
        .with_network_aliases(alias)
        .with_kwargs(platform="linux/amd64")
        .with_env("Mqtt__Host", settings.FLOTILLA_BROKER_ALIAS)
        .with_env("Mqtt__Port", settings.FLOTILLA_BROKER_PORT)
        .with_env("Mqtt__Password", mqtt_credentials.passwords["sara"])
        .with_env("Mqtt__Username", "sara")
        .with_env("ASPNETCORE_ENVIRONMENT", settings.ASPNETCORE_ENVIRONMENT)
        .with_env("Authentication__Provider", "Oidc")
        .with_env("AzureAd__Authority", keycloak.issuer_url)
        .with_env("AzureAd__ClientId", settings.SARA_AUDIENCE)
        # The frontend's origin, as the deployed appsettings list theirs.
        .with_env("AllowedOrigins__0", f"https://{settings.FLOTILLA_HOSTNAME}")
        .with_env("KeyVault__UseKeyVault", "false")
        .with_env("Database__postgresConnectionString", database_connection_string)
        .with_env("Storage__RawStorageAccount", settings.AZURITE_ACCOUNT)
        .with_env("Storage__AnonStorageAccount", settings.AZURITE_ACCOUNT)
        .with_env("Storage__VisStorageAccount", settings.AZURITE_ACCOUNT)
        .with_env(
            f"BlobStorage__{settings.AZURITE_ACCOUNT}__ConnectionString",
            raw_storage_connection_string,
        )
    )

    for purpose, (account, connection_string) in (analysis_storage or {}).items():
        container.with_env(f"Storage__{purpose}StorageAccount", account).with_env(
            f"BlobStorage__{account}__ConnectionString", connection_string
        )
    if argo is not None:
        kubeconfig, namespace = argo
        config_path = "/tmp/armada-kubeconfig"
        container.with_env("ArgoWorkflowsNamespace", namespace)
        container.with_env("KUBECONFIG", config_path)
        container.with_volume_mapping(kubeconfig, config_path)
    return trust_gateway_certificate(container, ca_certificate_file)
