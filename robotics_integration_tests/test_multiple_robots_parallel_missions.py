from typing import Dict, List

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.isar import (
    RobotConfig,
)
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.ui.flotilla import FlotillaUser
from robotics_integration_tests.ui.users import HULDRA_OPERATOR
from robotics_integration_tests.utilities.authentication_assertions import (
    assert_cannot_interfere_with_running_mission,
)
from robotics_integration_tests.utilities.blob_storage import (
    wait_for_all_mission_blobs,
)
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    wait_for_all_mission_run_statuses,
    wait_for_all_robot_statuses,
    wait_for_mission_run_of_mission,
)
from robotics_integration_tests.utilities.sara_backend_api import SaraInspectionApi
from robotics_integration_tests.utilities.teams_notifications import (
    wait_for_all_teams_notifications,
)


def _expected_mission_status(robot: RobotConfig) -> str:
    return "Failed" if robot.should_fail_normal_task else "Successful"


def _expected_robot_status(robot: RobotConfig) -> str:
    return "InterventionNeeded" if robot.should_fail_return_home else "Home"


# Every combination of mission and return-home success and failure.
ROSTER: List[RobotConfig] = [
    RobotConfig(name="MissionOkThenHome"),
    RobotConfig(name="MissionOkThenLost", should_fail_return_home=True),
    RobotConfig(name="MissionFailThenHome", should_fail_normal_task=True),
    RobotConfig(
        name="MissionFailThenLost",
        should_fail_normal_task=True,
        should_fail_return_home=True,
    ),
]


def test_robots_play_out_their_missions_without_interference(
    armada_with_robot_roster,
    sign_in_to_flotilla,
) -> None:
    """Each robot is given one mission and is then left alone."""
    armada: Armada = armada_with_robot_roster(ROSTER)
    backend_url: str = armada.flotilla_backend.backend_url

    operator: FlotillaUser = sign_in_to_flotilla(HULDRA_OPERATOR)
    mission_runs: Dict[str, Dict] = {}
    for config in ROSTER:
        target = armada.robots[config.name]
        mission = create_dummy_mission(backend_url, target.installation_code)
        operator.schedule_mission(mission, target)
        mission_runs[config.name] = wait_for_mission_run_of_mission(
            backend_url, mission["id"]
        )

    # The outcomes waited for below prove these had no effect.
    for robot in ROSTER:
        assert_cannot_interfere_with_running_mission(
            armada=armada, robot=armada.robots[robot.name]
        )

    completed_runs = wait_for_all_mission_run_statuses(
        backend_url,
        {
            mission_runs[robot.name]["id"]: _expected_mission_status(robot)
            for robot in ROSTER
        },
    )
    wait_for_all_robot_statuses(
        backend_url,
        {robot.name: _expected_robot_status(robot) for robot in ROSTER},
    )
    for robot in ROSTER:
        operator.expect_robot_status(
            armada.robots[robot.name], _expected_robot_status(robot)
        )

    _assert_blobs_and_notifications(armada, mission_runs)
    expected_tasks = {}
    for robot in ROSTER:
        mission_id = mission_runs[robot.name]["id"]
        expected_tasks[mission_id] = (
            {}
            if robot.should_fail_normal_task
            else {
                task["id"]: task["tagId"]
                for task in completed_runs[mission_id]["tasks"]
            }
        )
    SaraInspectionApi(armada.sara.backend_url).wait_for_mission_records(
        ROSTER[0].plant.installation_code, expected_tasks
    )


def _assert_blobs_and_notifications(
    armada: Armada, mission_runs: Dict[str, Dict]
) -> None:
    raw_storage_conn: str = armada.armada_storage.azurite_containers.get(
        settings.SARA_RAW_STORAGE_CONTAINER
    ).host_connection_string

    def expected_blob_count(robot: RobotConfig) -> int:
        if robot.should_fail_normal_task:
            return 0
        return len(mission_runs[robot.name].get("tasks", []))

    # The blob folder path contains the mission run ID, so blobs can be counted
    # per robot although every robot uploads to the same container.
    wait_for_all_mission_blobs(
        container_name=ROSTER[0].plant.installation_code.lower(),
        connection_string=raw_storage_conn,
        mission_blob_expectations={
            mission_runs[robot.name]["id"]: expected_blob_count(robot)
            for robot in ROSTER
        },
    )

    wait_for_all_teams_notifications(
        receiver=armada.teams_webhook_receiver,
        notification_expectations={
            robot.name: robot.should_fail_return_home for robot in ROSTER
        },
    )
