import time
from typing import Dict

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.isar import (
    IsarRobot,
    RobotConfig,
)
from robotics_integration_tests.ui.flotilla import FlotillaUser
from robotics_integration_tests.ui.users import HULDRA_OPERATOR
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    is_mission_run_status,
    wait_for_all_robot_statuses,
    wait_for_mission_run_of_mission,
    wait_for_mission_run_status,
    wait_for_second_task_status_of_mission_run,
)

TASK_DURATION_THAT_LEAVES_TIME_TO_INTERFERE_SECONDS = 15.0
TIMEOUT_SECONDS = 240

# On release from maintenance ISAR acts on the robot status it polled last.
# One that still says the robot is busy with the mission that maintenance
# stopped makes ISAR call for intervention instead of sending the robot home.
STATUS_POLL_INTERVAL_SECONDS = 1.0
SECONDS_FOR_ISAR_TO_SEE_THAT_THE_MISSION_HAS_STOPPED = 2 * STATUS_POLL_INTERVAL_SECONDS

MAINTENANCE_WHILE_IDLE = "MaintenanceWhileIdle"
MAINTENANCE_DURING_MISSION = "MaintenanceDuringMission"

# ISAR announces the interrupted mission on its mission_aborted topic, so
# Flotilla records it as Aborted rather than Cancelled. It is abandoned rather
# than resumed when the robot is released.
STATUS_OF_A_MISSION_INTERRUPTED_BY_MAINTENANCE = "Aborted"

ROSTER = [
    RobotConfig(name=MAINTENANCE_WHILE_IDLE),
    RobotConfig(
        name=MAINTENANCE_DURING_MISSION,
        task_duration_in_seconds=TASK_DURATION_THAT_LEAVES_TIME_TO_INTERFERE_SECONDS,
        status_poll_interval_in_seconds=STATUS_POLL_INTERVAL_SECONDS,
    ),
]


def test_maintenance_mode_while_idle_and_during_mission(
    armada_with_robot_roster,
    sign_in_to_flotilla,
) -> None:
    """The comment on an action is the ISAR states it drives the robot through."""
    armada: Armada = armada_with_robot_roster(ROSTER)
    backend_url: str = armada.flotilla_backend.backend_url
    idle: IsarRobot = armada.robots[MAINTENANCE_WHILE_IDLE]
    on_mission: IsarRobot = armada.robots[MAINTENANCE_DURING_MISSION]

    operator: FlotillaUser = sign_in_to_flotilla(HULDRA_OPERATOR)

    mission = create_dummy_mission(backend_url, on_mission.installation_code)
    operator.schedule_mission(mission, on_mission)
    mission_run: Dict = wait_for_mission_run_of_mission(backend_url, mission["id"])
    # Home -> Maintenance
    operator.set_maintenance_mode(idle)

    wait_for_second_task_status_of_mission_run(
        backend_url, mission_run["id"], "InProgress", timeout=TIMEOUT_SECONDS
    )
    # Monitor -> StoppingDueToMaintenance -> Maintenance
    operator.set_maintenance_mode(on_mission)

    wait_for_all_robot_statuses(
        backend_url,
        {
            MAINTENANCE_WHILE_IDLE: "Maintenance",
            MAINTENANCE_DURING_MISSION: "Maintenance",
        },
        timeout=TIMEOUT_SECONDS,
    )
    wait_for_mission_run_status(
        backend_url,
        mission_run["id"],
        STATUS_OF_A_MISSION_INTERRUPTED_BY_MAINTENANCE,
        timeout=TIMEOUT_SECONDS,
    )
    # Maintenance -> UnknownStatus -> Home
    operator.release_maintenance_mode(idle)
    time.sleep(SECONDS_FOR_ISAR_TO_SEE_THAT_THE_MISSION_HAS_STOPPED)
    # Maintenance -> UnknownStatus -> AwaitNextMission -> ReturningHome -> Home
    operator.release_maintenance_mode(on_mission)

    wait_for_all_robot_statuses(
        backend_url,
        {MAINTENANCE_WHILE_IDLE: "Home", MAINTENANCE_DURING_MISSION: "Home"},
        timeout=TIMEOUT_SECONDS,
    )
    for robot in (idle, on_mission):
        operator.expect_robot_status(robot, "Home")
    assert is_mission_run_status(
        backend_url, mission_run["id"], STATUS_OF_A_MISSION_INTERRUPTED_BY_MAINTENANCE
    ), "The interrupted mission must not be resumed when the robot is released"
