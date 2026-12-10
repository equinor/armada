from docker.models.networks import Network

from robotics_integration_tests.custom_containers.keycloak import FRONTEND_CLIENT
from robotics_integration_tests.custom_containers.stream_logging_docker_container import (
    StreamLoggingDockerContainer,
)
from robotics_integration_tests.settings.settings import settings


class FlotillaFrontend:
    def __init__(self, container: StreamLoggingDockerContainer, url: str) -> None:
        self.container: StreamLoggingDockerContainer = container
        # The public URL, which only resolves through the gateway.
        self.url: str = url


def create_flotilla_frontend_container(
    network: Network,
    image: str = "ghcr.io/equinor/flotilla-frontend:latest",
    name: str = "flotilla_frontend",
    port: int = 3001,
    alias: str = "flotilla_frontend",
    test_id: str = "",
) -> StreamLoggingDockerContainer:
    """The frontend as deployed: nginx serving the static build.

    The variables are those of the frontend patch in equinor/robotics-infrastructure,
    k8s_kustomize/robotics/overlays/<environment>/patches/frontend.yaml, with the
    gateway's hostnames in place of the environment's.
    """
    flotilla_url: str = f"https://{settings.FLOTILLA_HOSTNAME}"

    container: StreamLoggingDockerContainer = (
        StreamLoggingDockerContainer(image=image)
        .with_name(f"{name}-{test_id}")
        .with_exposed_ports(port)
        .with_network(network)
        .with_network_aliases(alias)
        .with_kwargs(platform="linux/amd64")
        .with_env("VITE_BACKEND_URL", f"{flotilla_url}/api")
        .with_env("VITE_BACKEND_API_SCOPE", settings.FLOTILLA_SCOPE)
        .with_env("VITE_FRONTEND_URL", f"{flotilla_url}/")
        .with_env("VITE_FRONTEND_BASE_ROUTE", "")
        .with_env("VITE_SARA_URL", f"https://{settings.SARA_HOSTNAME}")
        .with_env("VITE_SARA_API_SCOPE", settings.SARA_SCOPE)
        .with_env("VITE_AD_CLIENT_ID", FRONTEND_CLIENT)
        # Required by the frontend, unused once an authority is given.
        .with_env("VITE_AD_TENANT_ID", "robotics-local-tenant")
        .with_env("VITE_AUTH_AUTHORITY", settings.ISSUER_URL)
        # The frontend only accepts an authority in Local and IntegrationTest.
        .with_env("VITE_ENVIRONMENT", settings.ASPNETCORE_ENVIRONMENT)
    )

    return container
