from functools import partial
from typing import Dict, List

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.isar import (
    RobotConfig,
)
from robotics_integration_tests.ui.flotilla import FlotillaUser
from robotics_integration_tests.ui.users import HULDRA_OPERATOR
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    wait_for_all_mission_run_statuses,
    wait_for_all_robot_statuses,
    wait_for_mission_run_of_mission,
)

# isar-robot's battery model: it charges at home and discharges away from home,
# by a fixed amount per published sample.
BATTERY_PUBLISH_INTERVAL_SECONDS = 1.0
DISCHARGE_PER_SECOND = 0.4 / BATTERY_PUBLISH_INTERVAL_SECONDS
CHARGE_PER_SECOND = 2.0 / BATTERY_PUBLISH_INTERVAL_SECONDS
FULL_BATTERY = 100.0

DUMMY_MISSION_TASK_COUNT = 3
# Observed: a mission takes about this much longer than its tasks.
MISSION_START_AND_COMPLETION_SECONDS = 17.0

# Covers running low, recharging and, for the robot that was on a mission,
# running that mission again.
TIMEOUT_FOR_BATTERY_TO_RUN_DOWN_AND_RECHARGE_SECONDS = 600

_robot_that_starts_fully_charged_and_drains_quickly = partial(
    RobotConfig,
    initial_battery_level=FULL_BATTERY,
    battery_publish_interval_in_seconds=BATTERY_PUBLISH_INTERVAL_SECONDS,
    battery_poll_interval_in_seconds=1.0,
)

# ISAR sends a robot home as soon as its mission ends, so this one runs low on
# its way home.
# ReturningHome -> GoingToRecharging -> Recharging -> Home
LOW_BATTERY_WHILE_RETURNING_HOME = _robot_that_starts_fully_charged_and_drains_quickly(
    name="LowBatteryWhileReturningHome",
    task_duration_in_seconds=10.0,
    mission_battery_start_threshold=78.0,
    battery_recharge_threshold=98.0,
)
# Monitor -> StoppingGoToRecharge -> GoingToRechargingWithMission ->
# RechargingWithMission, then the mission is resumed
LOW_BATTERY_DURING_MISSION = _robot_that_starts_fully_charged_and_drains_quickly(
    name="LowBatteryDuringMission",
    task_duration_in_seconds=25.0,
    mission_battery_start_threshold=75.0,
    battery_recharge_threshold=96.0,
)

ROSTER: List[RobotConfig] = [
    LOW_BATTERY_WHILE_RETURNING_HOME,
    LOW_BATTERY_DURING_MISSION,
]


def _seconds_away_from_home_until_battery_runs_low(robot: RobotConfig) -> float:
    return (FULL_BATTERY - robot.mission_battery_start_threshold) / DISCHARGE_PER_SECOND


def _assert_the_batteries_run_low_at_the_intended_time() -> None:
    returning, on_mission = LOW_BATTERY_WHILE_RETURNING_HOME, LOW_BATTERY_DURING_MISSION

    mission_seconds: float = (
        DUMMY_MISSION_TASK_COUNT * returning.task_duration_in_seconds
        + MISSION_START_AND_COMPLETION_SECONDS
    )
    runs_low_after_seconds: float = _seconds_away_from_home_until_battery_runs_low(
        returning
    )
    assert (
        mission_seconds < runs_low_after_seconds
    ), "The returning robot must run low after its mission, not during it"
    # A simulated return home lasts at least one task duration.
    assert (
        runs_low_after_seconds < mission_seconds + returning.task_duration_in_seconds
    ), "The returning robot must run low before it is home and charges"

    # The waits in flotilla_backend_api poll once a second.
    seconds_spent_recharging: float = (
        returning.battery_recharge_threshold - returning.mission_battery_start_threshold
    ) / CHARGE_PER_SECOND
    assert (
        seconds_spent_recharging > 5
    ), "Recharging must last for several polls to be observed"

    assert (
        _seconds_away_from_home_until_battery_runs_low(on_mission)
        < DUMMY_MISSION_TASK_COUNT * on_mission.task_duration_in_seconds
    ), "The mission robot must run low while its mission still has tasks left"


# Checked on import, so that a change to the robots above that breaks the
# timing fails at once rather than as a timeout.
_assert_the_batteries_run_low_at_the_intended_time()


def test_low_battery_while_returning_home_and_during_mission(
    armada_with_robot_roster,
    sign_in_to_flotilla,
) -> None:
    """Each robot is given one mission and reaches recharging through its
    battery thresholds."""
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

    wait_for_all_robot_statuses(
        backend_url,
        {
            LOW_BATTERY_WHILE_RETURNING_HOME.name: "Recharging",
            # Only reachable when the stop handed the mission back as an
            # AbortedMission (equinor/isar#1176).
            LOW_BATTERY_DURING_MISSION.name: "RechargingWithMission",
        },
        timeout=TIMEOUT_FOR_BATTERY_TO_RUN_DOWN_AND_RECHARGE_SECONDS,
    )
    # The returning robot finished its mission before running low; the other
    # robot's mission is resumed once it has recharged.
    wait_for_all_mission_run_statuses(
        backend_url,
        {mission_runs[robot.name]["id"]: "Successful" for robot in ROSTER},
        timeout=TIMEOUT_FOR_BATTERY_TO_RUN_DOWN_AND_RECHARGE_SECONDS,
    )
    wait_for_all_robot_statuses(
        backend_url,
        {robot.name: "Home" for robot in ROSTER},
        timeout=TIMEOUT_FOR_BATTERY_TO_RUN_DOWN_AND_RECHARGE_SECONDS,
    )
    for robot in ROSTER:
        operator.expect_robot_status(armada.robots[robot.name], "Home")
