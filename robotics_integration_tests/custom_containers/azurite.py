from typing import Dict

from azure.core.exceptions import ResourceExistsError
from azure.storage.blob import BlobServiceClient
from docker.models.networks import Network
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from robotics_integration_tests.custom_containers.stream_logging_docker_container import (
    StreamLoggingDockerContainer,
)
from robotics_integration_tests.settings.settings import settings

_BLOB_SERVICE_LISTENING_LOG = "Azurite Blob service is successfully listening"


class AzuriteStorageContainer:
    def __init__(
        self,
        alias: str,
        container: StreamLoggingDockerContainer,
        docker_connection_string: str,
        host_connection_string: str,
        account: str = settings.AZURITE_ACCOUNT,
    ):
        self.alias = alias
        self.container = container
        self.docker_connection_string = docker_connection_string
        self.host_connection_string = host_connection_string
        self.account = account


class ArmadaStorage:
    def __init__(self, azurite_containers: Dict[str, AzuriteStorageContainer]) -> None:
        self.azurite_containers: Dict[str, AzuriteStorageContainer] = azurite_containers


def create_azurite_container(
    network: Network,
    name: str = "azurite",
    test_id: str = "",
    accounts: tuple[str, ...] = (settings.AZURITE_ACCOUNT,),
) -> StreamLoggingDockerContainer:
    # Command binds services to 0.0.0.0 so Docker can map ports
    cmd: str = (
        "azurite --blobHost 0.0.0.0 --queueHost 0.0.0.0 --tableHost 0.0.0.0 --skipApiVersionCheck"
    )

    account_config = ";".join(
        f"{account}:{settings.AZURITE_KEY}" for account in accounts
    )

    container: StreamLoggingDockerContainer = (
        StreamLoggingDockerContainer(image=settings.AZURITE_IMAGE, command=cmd)
        .with_name(f"{name}-{test_id}")
        .with_network(network)
        .with_network_aliases(name)
        .with_exposed_ports(10000)
        .with_env("AZURITE_ACCOUNTS", account_config)
    )
    return container


def wait_for_azurite_blob_service(
    container: StreamLoggingDockerContainer, timeout: float = 60
) -> None:
    LogMessageWaitStrategy(_BLOB_SERVICE_LISTENING_LOG).with_startup_timeout(
        timeout
    ).wait_until_ready(container)


def azurite_connection_string_for_containers(
    azurite_account: str, azurite_key: str, azurite_alias: str, port: int
) -> str:
    return (
        "DefaultEndpointsProtocol=http;"
        f"AccountName={azurite_account};"
        f"AccountKey={azurite_key};"
        f"BlobEndpoint=http://{azurite_alias}:{port}/{azurite_account};"
    )


def ensure_blob_containers(connection_string: str, *names: str) -> None:
    svc: BlobServiceClient = BlobServiceClient.from_connection_string(connection_string)
    for name in names:
        try:
            svc.create_container(name)
        except ResourceExistsError:
            pass
