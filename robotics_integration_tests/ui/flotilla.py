"""A person using the Flotilla frontend in a browser.

Elements are found by the frontend's `data-testid` attributes rather than by their
text, which is translated. The robot and mission status elements carry the status
they were given in `data-status`, since the text shown for it is translated too.
"""

import json
import re
from http import HTTPStatus
from typing import Dict

from loguru import logger
from playwright.sync_api import Locator, Page, Response, expect

from robotics_integration_tests.custom_containers.isar import IsarRobot, Plant
from robotics_integration_tests.ui.users import User
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    wait_for_mission_run_of_mission,
)

MISSION_CONTROL = "mission-control"
MISSION_SCHEDULING = "mission-scheduling"

_STATUS_TIMEOUT_MS = 60_000


class FlotillaUser:
    """A signed-in user looking at one plant.

    Every action is a click in the frontend, and is checked against the request
    the frontend sent for it: the frontend reports a refused request in a banner
    at most, so a click alone proves nothing. A user who `may_operate` must have
    every action accepted. One who may not must have every action refused, which
    is how a test asserts that someone cannot interfere.
    """

    def __init__(
        self,
        page: Page,
        user: User,
        flotilla_url: str,
        plant: Plant,
        may_operate: bool = True,
    ) -> None:
        self.page = page
        self.user = user
        self.plant = plant
        self.may_operate = may_operate
        self._plant_url = f"{flotilla_url}/{plant.installation_code}"

    def open_plant(self) -> None:
        """Open the plant, signing in on the realm's login page on the way."""
        mission_control_url = f"{self._plant_url}/{MISSION_CONTROL}"
        self.page.goto(mission_control_url)
        self.page.locator("#username").fill(self.user.username)
        self.page.locator("#password").fill(self.user.password)
        self.page.locator("#kc-login").click()
        self.page.wait_for_url(mission_control_url)

    def reload(self) -> None:
        """Reload the page, which fetches the plant's current state.

        Flotilla only pushes updates over SignalR to users who may operate the
        plant, so a user with read access sees a change when reloading.
        """
        self.page.reload()

    def schedule_mission(self, mission: Dict, robot: IsarRobot) -> None:
        """Queue a mission definition on a robot from the mission scheduling page."""
        self._open(MISSION_SCHEDULING)
        self.page.get_by_test_id(f"schedule-mission-{mission['id']}").click()

        # A plant's only robot is selected already, and selecting it again
        # would deselect it.
        robot_picker = self.page.get_by_test_id("schedule-mission-robot").get_by_role(
            "combobox"
        )
        if robot.name not in robot_picker.input_value():
            robot_picker.click()
            self.page.get_by_role(
                "option", name=re.compile(rf"^{re.escape(robot.name)} \(")
            ).click()

        self._act(
            self.page.get_by_test_id("confirm-schedule-mission"),
            f"/missions/schedule/{mission['id']}",
            f"schedule mission {mission['id']} on {robot.name}",
        )

    def pause_mission(self, robot: IsarRobot) -> None:
        self._act(
            self._on_robot_card(robot, "pause-mission"),
            f"/robots/{robot.robot_id}/pause",
            f"pause the mission of {robot.name}",
        )

    def resume_mission(self, robot: IsarRobot) -> None:
        self._act(
            self._on_robot_card(robot, "resume-mission"),
            f"/robots/{robot.robot_id}/resume",
            f"resume the mission of {robot.name}",
        )

    def stop_mission(self, robot: IsarRobot) -> None:
        self._on_robot_card(robot, "skip-mission").click()
        self._act(
            self._visible("confirm-skip-mission"),
            f"/robots/{robot.robot_id}/stop",
            f"stop the mission of {robot.name}",
        )

    def set_maintenance_mode(self, robot: IsarRobot) -> None:
        self._on_robot_page(
            robot,
            "set-maintenance-mode",
            f"/robots/set-maintenance-mode/{robot.robot_id}",
            f"set maintenance mode on {robot.name}",
        )

    def release_maintenance_mode(self, robot: IsarRobot) -> None:
        self._on_robot_page(
            robot,
            "release-maintenance-mode",
            f"/robots/release-maintenance-mode/{robot.robot_id}",
            f"release {robot.name} from maintenance mode",
        )

    def send_robots_to_dock(self) -> None:
        """Lock the plant down, which sends every robot on it to its dock."""
        self._open(MISSION_CONTROL)
        self.page.get_by_test_id("dock-robots").click()
        self._act(
            self.page.get_by_test_id("confirm-send-robots-to-dock"),
            f"/emergency-action/{self.plant.installation_code}/",
            f"send the robots on {self.plant.installation_code} to dock",
        )

    def dismiss_robots_from_dock(self) -> None:
        """Release the plant from lockdown."""
        self._open(MISSION_CONTROL)
        self.page.get_by_test_id("dock-robots").click()
        self._act(
            self.page.get_by_test_id("confirm-dismiss-robots-from-dock"),
            f"/emergency-action/{self.plant.installation_code}/clear-emergency-state",
            f"dismiss the robots on {self.plant.installation_code} from dock",
        )

    def expect_robot_status(
        self, robot: IsarRobot, status: str, timeout_ms: int = _STATUS_TIMEOUT_MS
    ) -> None:
        """Assert that the user is shown the robot in this status.

        The page is not reloaded, so the status must have reached it over SignalR.
        """
        self._open(MISSION_CONTROL)
        expect(
            self._robot_card(robot).get_by_test_id("robot-status")
        ).to_have_attribute("data-status", status, timeout=timeout_ms)

    def expect_mission_status(
        self, robot: IsarRobot, status: str, timeout_ms: int = _STATUS_TIMEOUT_MS
    ) -> None:
        """Assert that the user is shown the robot's current mission in this status."""
        expect(self._on_robot_card(robot, "mission-status")).to_have_attribute(
            "data-status", status, timeout=timeout_ms
        )

    def access_token(self, scope: str) -> str:
        """The access token the frontend holds for this user, as MSAL cached it."""
        entries: Dict[str, str] = self.page.evaluate(
            "() => Object.fromEntries(Object.entries(sessionStorage))"
        )
        for value in entries.values():
            try:
                entry = json.loads(value)
            except ValueError:
                continue
            if (
                isinstance(entry, dict)
                and entry.get("credentialType") == "AccessToken"
                and scope in entry.get("target", "").split()
            ):
                return entry["secret"]
        raise AssertionError(
            f"The frontend holds no access token with scope '{scope}' for "
            f"{self.user.username}"
        )

    def _open(self, section: str) -> None:
        """Go to a page of the plant the way a user does, by its navigation bar."""
        if self.page.url == f"{self._plant_url}/{section}":
            return
        self.page.get_by_test_id(f"nav-{section}").click()
        self.page.wait_for_url(f"{self._plant_url}/{section}")

    def _robot_card(self, robot: IsarRobot) -> Locator:
        return self.page.get_by_test_id(f"robot-card-{robot.robot_id}")

    def _visible(self, test_id: str, within: Locator | None = None) -> Locator:
        """The frontend renders some elements twice, one of them hidden by the
        screen width."""
        return (within or self.page).get_by_test_id(test_id).filter(visible=True)

    def _on_robot_card(self, robot: IsarRobot, test_id: str) -> Locator:
        self._open(MISSION_CONTROL)
        return self._visible(test_id, within=self._robot_card(robot))

    def _on_robot_page(
        self, robot: IsarRobot, test_id: str, request_path: str, description: str
    ) -> None:
        """Act on the robot's own page, and return to mission control."""
        self._on_robot_card(robot, "open-robot").click()
        self._act(self.page.get_by_test_id(test_id), request_path, description)
        self.page.go_back()
        self.page.wait_for_url(f"{self._plant_url}/{MISSION_CONTROL}")

    def _act(self, control: Locator, request_path: str, description: str) -> None:
        """Click a control and check the outcome of the request it sends."""
        with self.page.expect_response(
            lambda response: request_path in response.url
            and response.request.method == "POST"
        ) as response_info:
            control.click()
        response: Response = response_info.value

        if self.may_operate:
            assert response.ok, (
                f"{self.user.username} could not {description} in the frontend: "
                f"{response.request.method} {response.url} returned {response.status}"
            )
            logger.info(f"{self.user.username} did {description} in the frontend")
        else:
            assert response.status == HTTPStatus.FORBIDDEN, (
                f"{self.user.username} must not be able to {description}, but "
                f"{response.request.method} {response.url} returned "
                f"{response.status}, expected 403"
            )
            logger.info(
                f"{self.user.username} was refused to {description} in the frontend"
            )


def schedule_dummy_mission(
    backend_url: str, operator: FlotillaUser, robot: IsarRobot
) -> Dict:
    """Have the operator queue a new dummy mission on the robot.

    The mission definition is seeded over the API, as the frontend has no page
    for creating one. Returns the mission run that the operator's click created.
    """
    mission: Dict = create_dummy_mission(backend_url, robot.installation_code)
    operator.schedule_mission(mission, robot)
    mission_run: Dict = wait_for_mission_run_of_mission(backend_url, mission["id"])
    logger.info(
        f"{operator.user.username} scheduled mission {mission['id']} with run id "
        f"{mission_run['id']} on robot {robot.name}"
    )
    return mission_run
