"""Assertions that authentication is genuinely enforced.

Woven into real mission flows rather than run standalone: each service's own suite
covers its endpoints far more cheaply. What none of them can cover is whether
authentication is switched on in the deployed configuration, and whether a token
minted for one service is accepted by another.

Flotilla is probed at its public URL through the gateway, which is all of it that an
outside caller can reach when deployed. ISAR has no route through the gateway, so it
is probed on its own port, as by a caller already inside the cluster.
"""

from http import HTTPStatus
from typing import Dict, Optional

import requests
from loguru import logger

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.gateway import Gateway
from robotics_integration_tests.custom_containers.isar import IsarRobot
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.authentication import (
    retrieve_access_token_for_integration_tests_app,
    retrieve_access_token_with_insufficient_role,
)

_TIMEOUT = 30


def isar_url(robot: IsarRobot, path: str) -> str:
    port = robot.container.get_exposed_port(robot.port)
    return f"http://localhost:{port}/{path.lstrip('/')}"


def _request(
    method: str,
    url: str,
    token: Optional[str] = None,
    gateway: Optional[Gateway] = None,
) -> requests.Response:
    """Send a request to a mapped port, or to a public URL when given the gateway."""
    if gateway is not None:
        return gateway.request(method, url, token=token, timeout=_TIMEOUT)
    headers: Dict[str, str] = {"Authorization": f"Bearer {token}"} if token else {}
    return requests.request(method, url, headers=headers, timeout=_TIMEOUT)


def assert_authentication_is_enforced(url: str, method: str = "GET") -> None:
    """Fail unless an unauthenticated request is rejected.

    Called from the container fixtures, so it holds for every test. A stack that
    came up unsecured would otherwise pass the whole suite: every other assertion
    is about mission behaviour.
    """
    response = _request(method, url)

    if response.status_code not in (
        HTTPStatus.UNAUTHORIZED,
        HTTPStatus.FORBIDDEN,
    ):
        raise AssertionError(
            f"Authentication is NOT enforced: {method} {url} returned "
            f"{response.status_code} without a token, expected 401 or 403.\n"
            "The stack is running unsecured, which makes every other assertion "
            "in this suite meaningless. Check that the service is running with "
            f"ASPNETCORE_ENVIRONMENT={settings.ASPNETCORE_ENVIRONMENT} (or, for "
            "ISAR, that ISAR_AUTHENTICATION_ENABLED has not been turned off)."
        )

    logger.debug(f"Authentication enforced on {method} {url}")


def assert_token_for_another_service_is_rejected(
    method: str,
    url: str,
    scope: str,
    description: str,
    gateway: Optional[Gateway] = None,
) -> None:
    """A correctly signed token for a *different* service must be rejected.

    The token carries every role and is valid in every respect but its audience,
    so this exercises audience validation rather than signatures or roles.
    """
    token: str = retrieve_access_token_for_integration_tests_app(scope)
    response = _request(method, url, token=token, gateway=gateway)

    assert response.status_code == HTTPStatus.UNAUTHORIZED, (
        f"{description}: {method} {url} accepted a token issued for "
        f"scope '{scope}' and returned {response.status_code}, expected 401. "
        "Services must not accept tokens minted for a different audience."
    )


def assert_missing_role_is_rejected(
    method: str,
    url: str,
    scope: str,
    expected_status: HTTPStatus,
    description: str,
    gateway: Optional[Gateway] = None,
) -> None:
    """A token with the right audience but insufficient roles must be rejected.

    The token holds Role.ReadOnly.HUA rather than no roles at all: Flotilla answers
    403 for an insufficient role but 401 for an empty role set, so an empty one
    would prove something weaker.
    """
    token: str = retrieve_access_token_with_insufficient_role(scope)
    response = _request(method, url, token=token, gateway=gateway)

    assert response.status_code == expected_status, (
        f"{description}: {method} {url} returned {response.status_code} for a "
        f"token holding only Role.ReadOnly.HUA, expected {int(expected_status)}."
    )


def assert_cannot_interfere_with_running_mission(
    armada: Armada, robot: IsarRobot
) -> None:
    """An unauthorised caller must not be able to disturb a running mission.

    The caller is expected to go on asserting that the mission reached its normal
    outcome; that is what makes this a non-interference test rather than an
    endpoint probe.
    """
    backend_url: str = armada.gateway.flotilla_backend_url
    stop_mission_url: str = isar_url(robot, "/schedule/stop-mission")

    # No token at all, through the gateway. The fixtures assert this of the
    # service itself; this is the same of the way in that users have.
    response = _request("GET", f"{backend_url}/robots", gateway=armada.gateway)
    assert response.status_code == HTTPStatus.UNAUTHORIZED, (
        f"GET {backend_url}/robots returned {response.status_code} without a "
        "token, expected 401. The gateway must not let unauthenticated callers in."
    )

    # A SARA token must not open Flotilla.
    assert_token_for_another_service_is_rejected(
        method="GET",
        url=f"{backend_url}/robots",
        scope=settings.SARA_SCOPE,
        description="Flotilla accepted a SARA token",
        gateway=armada.gateway,
    )

    # Correct audience, but only read access to this installation.
    assert_missing_role_is_rejected(
        method="POST",
        url=f"{backend_url}/robots/{robot.robot_id}/stop",
        scope=settings.FLOTILLA_SCOPE,
        expected_status=HTTPStatus.FORBIDDEN,
        description="Flotilla allowed stop without a sufficient role",
        gateway=armada.gateway,
    )

    # A Flotilla token must not let anyone stop the robot directly.
    assert_token_for_another_service_is_rejected(
        method="POST",
        url=stop_mission_url,
        scope=settings.FLOTILLA_SCOPE,
        description="ISAR accepted a Flotilla token",
    )

    # Correct audience, but missing ISAR's REQUIRED_ROLE. ISAR answers 401 rather
    # than 403 here: validate_has_role raises fastapi-azure-auth's
    # InvalidAuthHttp, which subclasses UnauthorizedHttp.
    assert_missing_role_is_rejected(
        method="POST",
        url=stop_mission_url,
        scope=settings.ISAR_SCOPE,
        expected_status=HTTPStatus.UNAUTHORIZED,
        description="ISAR accepted a token without Mission.Control",
    )

    logger.info("Unauthorised attempts to interfere with the mission were rejected")


def assert_cannot_pause_mission(armada: Armada, robot: IsarRobot) -> None:
    """An unauthorised caller must not be able to pause a running mission."""
    backend_url: str = armada.gateway.flotilla_backend_url
    pause_url: str = f"{backend_url}/robots/{robot.robot_id}/pause"

    assert_token_for_another_service_is_rejected(
        method="POST",
        url=pause_url,
        scope=settings.SARA_SCOPE,
        description="Flotilla accepted a SARA token for pause",
        gateway=armada.gateway,
    )

    assert_missing_role_is_rejected(
        method="POST",
        url=pause_url,
        scope=settings.FLOTILLA_SCOPE,
        expected_status=HTTPStatus.FORBIDDEN,
        description="Flotilla allowed pause without a sufficient role",
        gateway=armada.gateway,
    )

    # Straight at the robot, bypassing Flotilla entirely.
    assert_token_for_another_service_is_rejected(
        method="POST",
        url=isar_url(robot, "/schedule/pause-mission"),
        scope=settings.FLOTILLA_SCOPE,
        description="ISAR accepted a Flotilla token for pause",
    )

    logger.info("Unauthorised attempts to pause the mission were rejected")


def assert_user_token_cannot_pause_mission(
    armada: Armada, robot: IsarRobot, token: str, username: str
) -> None:
    """A user's own token, taken out of their browser, must not do more straight
    at the API than the user may do in the frontend.
    """
    pause_url: str = (
        f"{armada.gateway.flotilla_backend_url}/robots/{robot.robot_id}/pause"
    )
    response = _request("POST", pause_url, token=token, gateway=armada.gateway)

    assert response.status_code == HTTPStatus.FORBIDDEN, (
        f"POST {pause_url} returned {response.status_code} for the token of "
        f"{username}, expected 403."
    )
    logger.info(f"The token of {username} was refused to pause the mission")
