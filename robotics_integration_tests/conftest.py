import os
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from functools import partial
from itertools import permutations
from pathlib import Path
from typing import Callable, Dict, Generator, List, NamedTuple

# Disable the testcontainers Reaper (Ryuk) before any testcontainers import.
# Ryuk is started lazily on the first container.start() call and queries its
# own port mapping with no retry, which races and fails sporadically when
# multiple pytest-xdist workers start containers in parallel. The suite
# already cleans up containers via `with` blocks on every fixture, so the
# Reaper's defense-in-depth value is minimal here.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

import pytest
import requests
from loguru import logger
from playwright.sync_api import Browser, BrowserContext, BrowserType
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.argo import (
    ANON_ACCOUNT,
    VIS_ACCOUNT,
    Argo,
    create_argo_environment,
)
from robotics_integration_tests.custom_containers.azurite import (
    create_azurite_container,
    azurite_connection_string_for_containers,
    ensure_blob_containers,
    wait_for_azurite_blob_service,
    ArmadaStorage,
    AzuriteStorageContainer,
)
from robotics_integration_tests.custom_containers.browser import (
    SERVER_PORT,
    create_browser_container,
)
from robotics_integration_tests.custom_containers.flotilla_backend import (
    create_flotilla_backend_container,
    FlotillaBackend,
)
from robotics_integration_tests.custom_containers.flotilla_frontend import (
    create_flotilla_frontend_container,
    FlotillaFrontend,
)
from robotics_integration_tests.custom_containers.gateway import (
    HTTPS_PORT,
    Gateway,
    create_gateway_container,
)
from robotics_integration_tests.custom_containers.isar import (
    create_isar_robot_container,
    HULDRA,
    IsarRobot,
    Plant,
    RobotConfig,
)
from robotics_integration_tests.custom_containers.migrations_runner import (
    create_migrations_runner_container,
    create_sara_migrations_runner_container,
)
from robotics_integration_tests.custom_containers.mosquitto import (
    create_flotilla_broker_container,
    FlotillaBroker,
)
from robotics_integration_tests.custom_containers.keycloak import (
    Keycloak,
    create_keycloak_container,
)
from robotics_integration_tests.custom_containers.postgres import (
    SaraDatabase,
    create_postgres_container,
    FlotillaDatabase,
    create_sara_postgres_container,
)
from robotics_integration_tests.custom_containers.sara import (
    Sara,
    create_sara_container,
)
from robotics_integration_tests.custom_containers.teams_webhook_receiver import (
    TeamsWebhookReceiver,
    create_teams_webhook_receiver_container,
)
from robotics_integration_tests.custom_containers.stream_logging_docker_container import (
    StreamLoggingDockerContainer,
)
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.ui.flotilla import FlotillaUser
from robotics_integration_tests.ui.users import User
from robotics_integration_tests.utilities.certificates import CertificateAuthority
from robotics_integration_tests.utilities.mqtt_credentials import (
    MqttCredentials,
    generate_mqtt_credentials,
)
from robotics_integration_tests.utilities.authentication import (
    configure_issuer,
    reset_issuer,
)
from robotics_integration_tests.utilities.authentication_assertions import (
    assert_authentication_is_enforced,
    isar_url,
)
from robotics_integration_tests.utilities.database_template import (
    DatabaseTemplateSpec,
    build_database_template,
)
from robotics_integration_tests.utilities.flotilla_backend_api import (
    find_registered_robot_in_flotilla,
    wait_for_all_robot_statuses,
    wait_for_backend_to_be_responsive,
    populate_database_with_minimum_models,
    wait_for_database_to_be_populated,
)
from robotics_integration_tests.utilities.run_once import run_once_per_session
from robotics_integration_tests.utilities.sara_backend_api import (
    wait_for_sara_to_be_responsive,
)


def _pull_latest_images() -> None:
    """Pull the latest versions of all container images used by the integration tests.

    Images that are run with platform="linux/amd64" are pulled with the
    --platform flag so that Docker fetches the correct manifest on Apple
    Silicon hosts instead of silently falling back to a stale cached image.
    """
    amd64_images = [
        settings.FLOTILLA_BACKEND_IMAGE,
        settings.FLOTILLA_FRONTEND_IMAGE,
        settings.FLOTILLA_BROKER_IMAGE,
        settings.ISAR_ROBOT_IMAGE,
        settings.SARA_IMAGE,
    ]
    native_images = [
        settings.POSTGRESQL_IMAGE,
        settings.AZURITE_IMAGE,
        settings.KEYCLOAK_IMAGE,
        settings.GATEWAY_IMAGE,
    ]

    for image in amd64_images:
        logger.info(f"Pulling image (linux/amd64): {image}")
        result = subprocess.run(
            ["docker", "pull", "--platform", "linux/amd64", image],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            logger.warning(f"Failed to pull {image}: {result.stderr.strip()}")
        else:
            logger.info(f"Successfully pulled {image}")

    for image in native_images:
        logger.info(f"Pulling image: {image}")
        result = subprocess.run(
            ["docker", "pull", image],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            logger.warning(f"Failed to pull {image}: {result.stderr.strip()}")
        else:
            logger.info(f"Successfully pulled {image}")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--sara-argo",
        action="store_true",
        help="Require real Argo for opted-in SARA assertions",
    )


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("--sara-argo"):
        kubeconfig = os.environ.get("ARMADA_ARGO_KUBECONFIG")
        if (
            not kubeconfig
            or not Path(kubeconfig).is_file()
            or not os.environ.get("ARMADA_ARGO_NODE")
        ):
            raise pytest.UsageError(
                "--sara-argo needs a cluster; run bash scripts/test_sara_with_argo.sh"
            )


def _uses_argo(request: pytest.FixtureRequest) -> bool:
    return request.config.getoption("--sara-argo") and bool(
        request.node.get_closest_marker("sara_argo")
    )


@pytest.fixture(scope="session")
def shared_session_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A directory shared by all pytest-xdist workers of this run, unique per run.

    Session-scoped fixtures run once per worker, so anything that should happen
    once per run goes through run_once_per_session with this directory.
    """
    base_temp: Path = tmp_path_factory.getbasetemp()
    return base_temp.parent if os.environ.get("PYTEST_XDIST_WORKER") else base_temp


@pytest.fixture(scope="session", autouse=True)
def pull_latest_images(shared_session_dir: Path):
    def pull(marker: Path) -> None:
        _pull_latest_images()
        marker.touch()

    run_once_per_session(shared_session_dir, "images-pulled", pull)


@pytest.fixture
def test_id():
    return uuid.uuid4().hex[:8]


@pytest.fixture
def network():
    with Network() as network:
        yield network


@pytest.fixture
def internet():
    """Where the users are: a network the gateway is on and no service is."""
    with Network() as internet:
        yield internet


@pytest.fixture
def keycloak(network: Network, test_id: str):
    """Local OpenID Connect issuer standing in for Azure Entra ID.

    The realm is imported from custom_realms/, the same file a developer mounts to
    run flotilla or sara against Keycloak locally, so a local run and a CI run
    exercise the same clients, scopes and roles.
    """
    container, issuer = create_keycloak_container(
        network=network,
        alias=settings.KEYCLOAK_ALIAS,
        port=settings.KEYCLOAK_PORT,
        test_id=test_id,
    )
    with container:
        wait_for_port_mapping_to_be_available(container=container, port=issuer.port)
        issuer.wait_until_ready()

        configure_issuer(issuer.host_url)
        try:
            yield issuer
        finally:
            reset_issuer()


@pytest.fixture
def certificate_authority() -> CertificateAuthority:
    """A throwaway authority signing every server certificate of this test."""
    return CertificateAuthority()


@pytest.fixture
def ca_certificate_file(
    certificate_authority: CertificateAuthority, tmp_path: Path
) -> Path:
    """The authority's certificate, for whatever must trust the gateway."""
    path: Path = tmp_path / "ca.pem"
    path.write_text(certificate_authority.certificate)
    return path


@pytest.fixture
def gateway(
    network: Network,
    internet: Network,
    keycloak: Keycloak,
    certificate_authority: CertificateAuthority,
    ca_certificate_file: Path,
    tmp_path: Path,
    test_id: str,
):
    """The one way in for browsers, and the services' way to the identity provider.

    Started before the services, which validate their first token through it. It
    answers to its public hostnames on both networks.
    """
    container, gateway = create_gateway_container(
        network=network,
        certificate_authority=certificate_authority,
        ca_certificate_file=ca_certificate_file,
        configuration_directory=tmp_path / "gateway",
        test_id=test_id,
    )
    with container:
        internet.connect(
            container.get_wrapped_container().id, network_aliases=gateway.hostnames
        )
        wait_for_port_mapping_to_be_available(container=container, port=HTTPS_PORT)
        gateway.wait_until_ready()
        yield gateway


FLOTILLA_DATABASE_CONNECTION_STRING: str = (
    f"Host={settings.DB_ALIAS}; Port={5432}; Username={settings.DB_USER}; Password={settings.DB_PASSWORD}; "
    f"Database={settings.DB_ALIAS}; SSL Mode=Disable;"
)
SARA_DATABASE_CONNECTION_STRING: str = (
    f"Host={settings.SARA_DB_ALIAS}; Port={5432}; Username={settings.SARA_DB_USER}; Password={settings.SARA_DB_PASSWORD}; "
    f"Database={settings.SARA_DB_ALIAS}; SSL Mode=Disable;"
)


FLOTILLA_DATABASE_TEMPLATE = DatabaseTemplateSpec(
    file_name="flotilla-database-template.sql",
    create_database=create_postgres_container,
    create_migrations_runner=create_migrations_runner_container,
    connection_string=FLOTILLA_DATABASE_CONNECTION_STRING,
)
SARA_DATABASE_TEMPLATE = DatabaseTemplateSpec(
    file_name="sara-database-template.sql",
    create_database=create_sara_postgres_container,
    create_migrations_runner=create_sara_migrations_runner_container,
    connection_string=SARA_DATABASE_CONNECTION_STRING,
)


class DatabaseTemplates(NamedTuple):
    """Dumps of fully migrated databases, loaded by each test's own database."""

    flotilla: Path
    sara: Path


@pytest.fixture(scope="session")
def database_templates(shared_session_dir: Path) -> DatabaseTemplates:
    """Run the flotilla and sara migrations once per run, side by side."""

    def build(spec: DatabaseTemplateSpec) -> Path:
        return run_once_per_session(
            shared_session_dir,
            spec.file_name,
            partial(build_database_template, spec=spec),
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        flotilla, sara = executor.map(
            build, (FLOTILLA_DATABASE_TEMPLATE, SARA_DATABASE_TEMPLATE)
        )
    return DatabaseTemplates(flotilla=flotilla, sara=sara)


@pytest.fixture
def flotilla_database(
    network: Network, test_id: str, database_templates: DatabaseTemplates
):
    # Starting the container waits for a connection over the network, which
    # postgres only accepts once the template has been loaded.
    with create_postgres_container(
        network, test_id=test_id, init_sql_path=database_templates.flotilla
    ) as database:
        wait_for_port_mapping_to_be_available(container=database, port=5432)
        logger.info(
            f"Postgres URL: {database.get_connection_url()}, "
            f"Port: {database.get_exposed_port(5432)}"
        )

        yield FlotillaDatabase(
            database=database,
            connection_string=FLOTILLA_DATABASE_CONNECTION_STRING,
            alias=settings.DB_ALIAS,
        )


@pytest.fixture
def sara_database(
    network: Network, test_id: str, database_templates: DatabaseTemplates
):
    with create_sara_postgres_container(
        network, test_id=test_id, init_sql_path=database_templates.sara
    ) as database:
        wait_for_port_mapping_to_be_available(container=database, port=5432)
        logger.info(
            f"Postgres URL: {database.get_connection_url()}, "
            f"Port: {database.get_exposed_port(5432)}"
        )

        yield SaraDatabase(
            database=database,
            connection_string=SARA_DATABASE_CONNECTION_STRING,
            alias=settings.SARA_DB_ALIAS,
        )


@pytest.fixture
def armada_storage(network: Network, test_id: str, request: pytest.FixtureRequest):
    raw_account = settings.AZURITE_ACCOUNT
    location_accounts = (
        {
            settings.SARA_ANON_STORAGE_CONTAINER: ANON_ACCOUNT,
            settings.SARA_VIS_STORAGE_CONTAINER: VIS_ACCOUNT,
        }
        if _uses_argo(request)
        else {}
    )
    with ExitStack() as stack:
        azurite_containers: Dict[str, AzuriteStorageContainer] = {}

        started_containers: dict[str, StreamLoggingDockerContainer] = {
            azurite_container_alias: stack.enter_context(
                create_azurite_container(
                    network=network,
                    name=azurite_container_alias,
                    test_id=test_id,
                    accounts=(
                        (raw_account, location_accounts[azurite_container_alias])
                        if azurite_container_alias in location_accounts
                        else (raw_account,)
                    ),
                )
            )
            for azurite_container_alias in settings.AZURITE_ALIASES
        }

        for azurite_container_alias, container in started_containers.items():
            wait_for_port_mapping_to_be_available(container=container, port=10000)
            wait_for_azurite_blob_service(container)

            account = location_accounts.get(azurite_container_alias, raw_account)
            docker_connection_string: str = azurite_connection_string_for_containers(
                account,
                settings.AZURITE_KEY,
                azurite_container_alias,
                port=10000,
            )
            host_connection_string: str = azurite_connection_string_for_containers(
                account,
                settings.AZURITE_KEY,
                "localhost",
                port=container.get_exposed_port(10000),
            )
            azurite_containers[azurite_container_alias] = AzuriteStorageContainer(
                alias=azurite_container_alias,
                container=container,
                docker_connection_string=docker_connection_string,
                host_connection_string=host_connection_string,
                account=account,
            )

            ensure_blob_containers(host_connection_string, "hua", "kaa", "nls", "test")
            if (
                azurite_container_alias == settings.SARA_ANON_STORAGE_CONTAINER
                and account != raw_account
            ):
                # ISAR writes metadata to the anonymized server under the raw account.
                ensure_blob_containers(
                    azurite_connection_string_for_containers(
                        raw_account,
                        settings.AZURITE_KEY,
                        "localhost",
                        container.get_exposed_port(10000),
                    ),
                    "hua",
                    "kaa",
                    "nls",
                    "test",
                )

        yield ArmadaStorage(azurite_containers=azurite_containers)


@pytest.fixture
def mqtt_credentials(certificate_authority: CertificateAuthority) -> MqttCredentials:
    """A throwaway broker certificate and password set for this test."""
    return generate_mqtt_credentials(
        certificate_authority, broker_hostname=settings.FLOTILLA_BROKER_ALIAS
    )


@pytest.fixture
def flotilla_broker(network: Network, test_id: str, mqtt_credentials: MqttCredentials):
    with create_flotilla_broker_container(
        network=network,
        mqtt_credentials=mqtt_credentials,
        image=settings.FLOTILLA_BROKER_IMAGE,
        name=settings.FLOTILLA_BROKER_NAME,
        port=settings.FLOTILLA_BROKER_PORT,
        alias=settings.FLOTILLA_BROKER_ALIAS,
        test_id=test_id,
    ) as broker:
        wait_for_port_mapping_to_be_available(
            container=broker, port=settings.FLOTILLA_BROKER_PORT
        )

        yield FlotillaBroker(
            broker=broker,
            name=settings.FLOTILLA_BROKER_NAME,
            port=settings.FLOTILLA_BROKER_PORT,
            alias=settings.FLOTILLA_BROKER_ALIAS,
        )


@pytest.fixture
def teams_webhook_receiver(network: Network, test_id: str):
    container, receiver = create_teams_webhook_receiver_container(
        network=network,
        test_id=test_id,
    )
    with container:
        wait_for_port_mapping_to_be_available(container=container, port=receiver.port)
        yield receiver


@pytest.fixture
def flotilla_backend(
    network: Network,
    keycloak: Keycloak,
    gateway: Gateway,
    flotilla_database: FlotillaDatabase,
    teams_webhook_receiver: TeamsWebhookReceiver,
    mqtt_credentials: MqttCredentials,
    test_id: str,
):
    with create_flotilla_backend_container(
        network=network,
        keycloak=keycloak,
        ca_certificate_file=gateway.ca_certificate_file,
        database_connection_string=flotilla_database.connection_string,
        teams_notification_webhook_url=teams_webhook_receiver.internal_url,
        mqtt_credentials=mqtt_credentials,
        image=settings.FLOTILLA_BACKEND_IMAGE,
        name=settings.FLOTILLA_BACKEND_NAME,
        port=settings.FLOTILLA_BACKEND_PORT,
        alias=settings.FLOTILLA_BACKEND_ALIAS,
        test_id=test_id,
    ) as flotilla_backend:
        wait_for_port_mapping_to_be_available(
            container=flotilla_backend, port=settings.FLOTILLA_BACKEND_PORT
        )

        backend_url: str = f"http://localhost:{flotilla_backend.get_exposed_port(8000)}"
        wait_for_backend_to_be_responsive(backend_url=backend_url)
        assert_authentication_is_enforced(f"{backend_url}/robots")
        populate_database_with_minimum_models(backend_url=backend_url)
        wait_for_database_to_be_populated(backend_url=backend_url)

        yield FlotillaBackend(
            flotilla_backend=flotilla_backend,
            backend_url=backend_url,
            name=settings.FLOTILLA_BACKEND_NAME,
            port=settings.FLOTILLA_BACKEND_PORT,
            alias=settings.FLOTILLA_BACKEND_ALIAS,
        )


@pytest.fixture
def argo_environment(request: pytest.FixtureRequest):
    return request.getfixturevalue("_argo_environment") if _uses_argo(request) else None


@pytest.fixture
def _argo_environment(
    network: Network, armada_storage: ArmadaStorage, test_id: str, tmp_path: Path
):
    with create_argo_environment(network, armada_storage, test_id, tmp_path) as argo:
        yield argo


@pytest.fixture
def sara(
    network: Network,
    keycloak: Keycloak,
    gateway: Gateway,
    sara_database: SaraDatabase,
    armada_storage: ArmadaStorage,
    mqtt_credentials: MqttCredentials,
    test_id: str,
    argo_environment: Argo | None,
):
    argo = argo_environment
    analysis_storage = {}
    if argo:
        for purpose, alias in (
            ("Anon", settings.SARA_ANON_STORAGE_CONTAINER),
            ("Vis", settings.SARA_VIS_STORAGE_CONTAINER),
        ):
            location = armada_storage.azurite_containers[alias]
            analysis_storage[purpose] = (
                location.account,
                location.docker_connection_string,
            )

    with create_sara_container(
        network=network,
        keycloak=keycloak,
        ca_certificate_file=gateway.ca_certificate_file,
        database_connection_string=sara_database.connection_string,
        raw_storage_connection_string=armada_storage.azurite_containers[
            settings.SARA_RAW_STORAGE_CONTAINER
        ].docker_connection_string,
        mqtt_credentials=mqtt_credentials,
        image=settings.SARA_IMAGE,
        name=settings.SARA_NAME,
        port=settings.SARA_PORT,
        alias=settings.SARA_ALIAS,
        test_id=test_id,
        analysis_storage=analysis_storage,
        argo=(argo.sara_kubeconfig, argo.namespace) if argo else None,
    ) as sara_container:
        wait_for_port_mapping_to_be_available(
            container=sara_container, port=settings.SARA_PORT
        )

        sara_url: str = f"http://localhost:{sara_container.get_exposed_port(8100)}"
        wait_for_sara_to_be_responsive(sara_url=sara_url)
        assert_authentication_is_enforced(f"{sara_url}/api/analysis")

        yield Sara(
            sara=sara_container,
            backend_url=sara_url,
            name=settings.SARA_NAME,
            port=settings.SARA_PORT,
            alias=settings.SARA_ALIAS,
        )


@pytest.fixture
def flotilla_frontend(
    network: Network,
    gateway: Gateway,
    flotilla_backend: FlotillaBackend,
    test_id: str,
):
    with create_flotilla_frontend_container(
        network=network,
        image=settings.FLOTILLA_FRONTEND_IMAGE,
        name=settings.FLOTILLA_FRONTEND_NAME,
        port=settings.FLOTILLA_FRONTEND_PORT,
        alias=settings.FLOTILLA_FRONTEND_ALIAS,
        test_id=test_id,
    ) as container:
        wait_for_frontend_to_be_served(gateway)
        yield FlotillaFrontend(container=container, url=gateway.flotilla_url)


@pytest.fixture
def armada_without_robots(
    network: Network,
    test_id: str,
    keycloak: Keycloak,
    gateway: Gateway,
    flotilla_frontend: FlotillaFrontend,
    flotilla_broker: FlotillaBroker,
    flotilla_database: FlotillaDatabase,
    flotilla_backend: FlotillaBackend,
    sara_database: SaraDatabase,
    sara: Sara,
    armada_storage: ArmadaStorage,
    teams_webhook_receiver: TeamsWebhookReceiver,
    mqtt_credentials: MqttCredentials,
):
    armada: Armada = Armada()

    armada.network = network
    armada.test_id = test_id
    armada.keycloak = keycloak
    armada.gateway = gateway
    armada.flotilla_frontend = flotilla_frontend
    armada.sara_database = sara_database
    armada.sara = sara
    armada.flotilla_database = flotilla_database
    armada.armada_storage = armada_storage
    armada.flotilla_broker = flotilla_broker
    armada.flotilla_backend = flotilla_backend
    armada.teams_webhook_receiver = teams_webhook_receiver
    armada.mqtt_credentials = mqtt_credentials

    yield armada


def _blob_connection_strings(armada: Armada) -> tuple[str, str]:
    """In-network Azurite connection strings for ISAR's data and metadata stores."""
    containers = armada.armada_storage.azurite_containers
    return (
        containers[settings.SARA_RAW_STORAGE_CONTAINER].docker_connection_string,
        azurite_connection_string_for_containers(
            settings.AZURITE_ACCOUNT,
            settings.AZURITE_KEY,
            settings.SARA_ANON_STORAGE_CONTAINER,
            port=10000,
        ),
    )


def _assert_robots_require_authentication(armada: Armada) -> None:
    """Confirm every ISAR robot rejects unauthenticated callers.

    An unauthenticated POST is refused before the handler runs, so this cannot
    disturb the robot's state machine.
    """
    for robot in armada.robots.values():
        assert_authentication_is_enforced(
            isar_url(robot, "/schedule/stop-mission"), method="POST"
        )


def _assert_no_robot_name_contains_another(roster: List[RobotConfig]) -> None:
    names = [robot_config.name for robot_config in roster]
    clashing = [(a, b) for a, b in permutations(names, 2) if a in b]
    assert not clashing, (
        f"Teams notifications are matched to a robot by substring, so no robot "
        f"name may equal or be contained in another: {clashing}"
    )


def _start_robot_roster(
    armada: Armada, roster: List[RobotConfig], stack: ExitStack
) -> Armada:
    """Start one ISAR container per robot config and find each one in Flotilla.

    Flotilla registers a robot when ISAR announces itself over MQTT, as it does
    in the deployed environments.
    """
    _assert_no_robot_name_contains_another(roster)
    blob_conn_data, blob_conn_metadata = _blob_connection_strings(armada)
    backend_url: str = armada.flotilla_backend.backend_url
    containers: List[StreamLoggingDockerContainer] = []

    for robot_config in roster:
        container = stack.enter_context(
            create_isar_robot_container(
                network=armada.network,
                openid_config_url=armada.keycloak.openid_config_url,
                ca_certificate_file=armada.gateway.ca_certificate_file,
                mqtt_credentials=armada.mqtt_credentials,
                config=robot_config,
                image=settings.ISAR_ROBOT_IMAGE,
                port=settings.ISAR_ROBOT_PORT,
                blob_storage_connection_string_data=blob_conn_data,
                blob_storage_connection_string_metadata=blob_conn_metadata,
                test_id=armada.test_id,
            )
        )

        wait_for_port_mapping_to_be_available(
            container=container, port=settings.ISAR_ROBOT_PORT
        )
        containers.append(container)

    # Every robot is started before the first is looked up, so that they
    # announce themselves side by side.
    for robot_config, container in zip(roster, containers, strict=True):
        robot_id, installation_code = find_registered_robot_in_flotilla(
            backend_url=backend_url,
            robot_container=container,
        )

        armada.robots[robot_config.name] = IsarRobot(
            container=container,
            name=robot_config.name,
            robot_id=robot_id,
            port=settings.ISAR_ROBOT_PORT,
            alias=robot_config.alias,
            installation_code=installation_code,
        )

    # Waited for together, so that the robots boot side by side. The timeout is
    # generous because every test in a parallel run boots its robots at the
    # same time, which has taken a robot close to a minute instead of ten seconds.
    wait_for_all_robot_statuses(
        backend_url,
        {robot_config.name: "Home" for robot_config in roster},
        timeout=180,
    )
    _assert_robots_require_authentication(armada)
    armada.log_startup_info()
    return armada


@pytest.fixture
def armada_with_robot_roster(armada_without_robots: Armada):
    """Factory yielding an armada with a roster of one or more ISAR robots.

    Tests call it with a list of ``RobotConfig``, which each test file
    defines for itself.
    """
    with ExitStack() as stack:

        def _start(roster: List[RobotConfig]) -> Armada:
            return _start_robot_roster(armada_without_robots, roster, stack)

        yield _start


@pytest.fixture
def browser(
    browser_type: BrowserType,
    browser_type_launch_args: Dict,
    internet: Network,
    gateway: Gateway,
    tmp_path: Path,
    test_id: str,
) -> Generator[Browser, None, None]:
    """A browser in a container outside the stack's network, as a user's machine is.

    Replaces pytest-playwright's browser on the host: this one resolves the public
    hostnames to the gateway and can reach nothing else of the stack.
    """
    if browser_type_launch_args.get("headless") is False:
        raise pytest.UsageError(
            "--headed is not available: the browser runs in a container without a "
            "display. Use --tracing, --screenshot or --video instead."
        )

    container, user_browser = create_browser_container(
        network=internet,
        gateway=gateway,
        configuration_directory=tmp_path / "browser",
        test_id=test_id,
    )
    with container:
        wait_for_port_mapping_to_be_available(container=container, port=SERVER_PORT)
        browser: Browser = user_browser.connect(
            browser_type, slow_mo=browser_type_launch_args.get("slow_mo")
        )
        yield browser
        browser.close()


@pytest.fixture
def sign_in_to_flotilla(
    new_context: Callable[..., BrowserContext], flotilla_frontend: FlotillaFrontend
) -> Callable[..., FlotillaUser]:
    """Factory signing a user in to Flotilla in a browser context of their own.

    Each call is a separate person at a separate machine: nothing is shared
    between the contexts.
    """

    def _sign_in(
        user: User, plant: Plant = HULDRA, may_operate: bool = True
    ) -> FlotillaUser:
        flotilla_user = FlotillaUser(
            page=new_context().new_page(),
            user=user,
            flotilla_url=flotilla_frontend.url,
            plant=plant,
            may_operate=may_operate,
        )
        flotilla_user.open_plant()
        return flotilla_user

    return _sign_in


def wait_for_frontend_to_be_served(gateway: Gateway, timeout: int = 60) -> None:
    """Block until the frontend answers through the gateway, signing in at the realm."""
    deadline: float = time.monotonic() + timeout
    last_error: Exception | str | None = None
    while time.monotonic() < deadline:
        try:
            response = gateway.request("GET", gateway.flotilla_url, timeout=5)
            if response.ok:
                break
            last_error = f"{response.status_code} from {gateway.flotilla_url}"
        except requests.RequestException as error:
            last_error = error
        time.sleep(0.5)
    else:
        raise TimeoutError(
            f"frontend was not served through the gateway within {timeout}s: "
            f"{last_error}"
        )

    # An image without VITE_AUTH_AUTHORITY signs in at Entra ID whatever it is
    # given, and every test would time out at a Microsoft login page.
    assert f"window.VITE_AUTH_AUTHORITY = '{settings.ISSUER_URL}'" in response.text, (
        f"The frontend image {settings.FLOTILLA_FRONTEND_IMAGE} does not take its "
        "authority from VITE_AUTH_AUTHORITY, so it cannot sign in at the local "
        "realm. Use an image built from a flotilla version that supports it."
    )


def wait_for_port_mapping_to_be_available(
    container: DockerContainer, port: int, timeout: int = 60, delay: int = 2
) -> None:
    now: datetime = datetime.now()
    while (datetime.now() - now).seconds < timeout:
        try:
            container.get_exposed_port(port)
            return
        except ConnectionError:
            logger.warning(
                f"Port {port} not yet available, waiting for {delay} seconds..."
            )
            time.sleep(delay)
            continue

    raise ConnectionError(
        f"Port mapping for container {container.image} on port {port} not available within timeout"
    )
