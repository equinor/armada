from typing import Dict

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.isar import (
    HULDRA,
    KAARSTO,
    IsarRobot,
    RobotConfig,
)
from robotics_integration_tests.ui.flotilla import FlotillaUser
from robotics_integration_tests.ui.users import HULDRA_OPERATOR, KAARSTO_OPERATOR
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    is_robot_status,
    wait_for_all_mission_run_statuses,
    wait_for_all_robot_statuses,
    wait_for_mission_run_of_mission,
    wait_for_mission_run_status,
    wait_for_robot_status,
    wait_for_second_task_status_of_mission_run,
)

TIMEOUT_SECONDS = 240

# Lockdown is triggered once the idle robot is away from home and the other
# has tasks left. These durations make the two overlap for about 25 seconds.
SHORT_TASK_DURATION_SECONDS = 5.0
TASK_DURATION_THAT_OUTLASTS_THE_SHORT_MISSION_SECONDS = 25.0

# The robot is Available for this long after its positioning mission, which is
# the window for the test to trigger lockdown before ISAR sends the robot home.
RETURN_HOME_DELAY_THAT_LETS_THE_TEST_GO_FIRST_SECONDS = 30

# A simulated return home lasts about one task duration, which is the window
# for the test to pause it.
TASK_DURATION_THAT_LEAVES_TIME_TO_PAUSE_RETURN_HOME_SECONDS = 15.0
PROMPT_RETURN_HOME_DELAY_SECONDS = 5

LOCKED_DOWN_PLANT = KAARSTO
OTHER_PLANT = HULDRA

LOCKDOWN_WHILE_IDLE = "LockdownWhileIdle"
LOCKDOWN_DURING_MISSION = "LockdownDuringMission"
LOCKDOWN_WHILE_RETURN_HOME_PAUSED = "LockdownWhileReturnHomePaused"
BYSTANDER_ON_ANOTHER_PLANT = "BystanderOnAnotherPlant"

LOCKED_DOWN_ROBOTS = [
    # A robot that is already home enters Lockdown directly, so this one is
    # sent away first.
    RobotConfig(
        name=LOCKDOWN_WHILE_IDLE,
        task_duration_in_seconds=SHORT_TASK_DURATION_SECONDS,
        return_home_delay_in_seconds=RETURN_HOME_DELAY_THAT_LETS_THE_TEST_GO_FIRST_SECONDS,
        plant=LOCKED_DOWN_PLANT,
    ),
    RobotConfig(
        name=LOCKDOWN_DURING_MISSION,
        task_duration_in_seconds=TASK_DURATION_THAT_OUTLASTS_THE_SHORT_MISSION_SECONDS,
        plant=LOCKED_DOWN_PLANT,
    ),
    # Paused on its way home before the lockdown, and stays paused until then.
    RobotConfig(
        name=LOCKDOWN_WHILE_RETURN_HOME_PAUSED,
        task_duration_in_seconds=TASK_DURATION_THAT_LEAVES_TIME_TO_PAUSE_RETURN_HOME_SECONDS,
        return_home_delay_in_seconds=PROMPT_RETURN_HOME_DELAY_SECONDS,
        plant=LOCKED_DOWN_PLANT,
    ),
]

# Given its mission during the lockdown, which it must complete.
BYSTANDER = RobotConfig(name=BYSTANDER_ON_ANOTHER_PLANT, plant=OTHER_PLANT)

ROSTER = [*LOCKED_DOWN_ROBOTS, BYSTANDER]


def test_lockdown_of_one_plant_leaves_another_plant_alone(
    armada_with_robot_roster,
    sign_in_to_flotilla,
) -> None:
    """Lockdown is installation-wide. A robot on another plant than the one
    that is locked down must carry on.

    The comment on an action is the ISAR states it drives the robot through.
    """
    armada: Armada = armada_with_robot_roster(ROSTER)
    backend_url: str = armada.flotilla_backend.backend_url
    idle: IsarRobot = armada.robots[LOCKDOWN_WHILE_IDLE]
    on_mission: IsarRobot = armada.robots[LOCKDOWN_DURING_MISSION]
    bystander: IsarRobot = armada.robots[BYSTANDER_ON_ANOTHER_PLANT]
    paused: IsarRobot = armada.robots[LOCKDOWN_WHILE_RETURN_HOME_PAUSED]

    # Each operator holds the role for one plant, and is shown that plant only.
    operator_on_plant_to_be_locked_down: FlotillaUser = sign_in_to_flotilla(
        KAARSTO_OPERATOR, plant=LOCKED_DOWN_PLANT
    )
    operator_on_unaffected_plant: FlotillaUser = sign_in_to_flotilla(
        HULDRA_OPERATOR, plant=OTHER_PLANT
    )

    # ReturnHomePaused has no timer, so this robot is parked there first and
    # the timing of the other two is left alone.
    mission = create_dummy_mission(backend_url, paused.installation_code)
    operator_on_plant_to_be_locked_down.schedule_mission(mission, paused)
    paused_run: Dict = wait_for_mission_run_of_mission(backend_url, mission["id"])
    wait_for_robot_status(
        backend_url,
        LOCKDOWN_WHILE_RETURN_HOME_PAUSED,
        "ReturningHome",
        timeout=TIMEOUT_SECONDS,
    )
    # ReturningHome -> PausingReturnHome -> ReturnHomePaused
    operator_on_plant_to_be_locked_down.pause_mission(paused)
    wait_for_robot_status(
        backend_url,
        LOCKDOWN_WHILE_RETURN_HOME_PAUSED,
        "ReturnHomePaused",
        timeout=TIMEOUT_SECONDS,
    )

    mission = create_dummy_mission(backend_url, idle.installation_code)
    operator_on_plant_to_be_locked_down.schedule_mission(mission, idle)
    idle_run: Dict = wait_for_mission_run_of_mission(backend_url, mission["id"])

    mission = create_dummy_mission(backend_url, on_mission.installation_code)
    operator_on_plant_to_be_locked_down.schedule_mission(mission, on_mission)
    interrupted_run: Dict = wait_for_mission_run_of_mission(backend_url, mission["id"])

    wait_for_mission_run_status(
        backend_url, idle_run["id"], "Successful", timeout=TIMEOUT_SECONDS
    )
    wait_for_robot_status(
        backend_url, LOCKDOWN_WHILE_IDLE, "Available", timeout=TIMEOUT_SECONDS
    )
    wait_for_second_task_status_of_mission_run(
        backend_url, interrupted_run["id"], "InProgress", timeout=TIMEOUT_SECONDS
    )
    # AwaitNextMission -> GoingToLockdown -> Lockdown
    # Monitor -> StoppingGoToLockdown -> GoingToLockdownWithMission ->
    # LockdownWithMission
    # ReturnHomePaused -> GoingToLockdown -> Lockdown, by resuming the paused
    # return home rather than starting a new one
    operator_on_plant_to_be_locked_down.send_robots_to_dock()
    # A robot caught by a lockdown holds its mission until release, so this
    # mission can only succeed if the bystander's plant is unaffected.
    mission = create_dummy_mission(backend_url, bystander.installation_code)
    operator_on_unaffected_plant.schedule_mission(mission, bystander)
    bystander_run: Dict = wait_for_mission_run_of_mission(backend_url, mission["id"])

    wait_for_all_robot_statuses(
        backend_url,
        {robot.name: "Lockdown" for robot in LOCKED_DOWN_ROBOTS},
        timeout=TIMEOUT_SECONDS,
    )
    wait_for_mission_run_status(
        backend_url, bystander_run["id"], "Successful", timeout=TIMEOUT_SECONDS
    )
    wait_for_robot_status(
        backend_url, BYSTANDER_ON_ANOTHER_PLANT, "Home", timeout=TIMEOUT_SECONDS
    )
    operator_on_unaffected_plant.expect_robot_status(bystander, "Home")
    for robot in LOCKED_DOWN_ROBOTS:
        assert is_robot_status(backend_url, robot.name, "Lockdown"), (
            f"{robot.name} must still be in Lockdown when "
            f"{BYSTANDER_ON_ANOTHER_PLANT} has completed its mission"
        )

    operator_on_plant_to_be_locked_down.dismiss_robots_from_dock()

    # Flotilla shows Lockdown and LockdownWithMission alike. Only the latter
    # has a mission to resume on release.
    wait_for_all_mission_run_statuses(
        backend_url,
        {
            idle_run["id"]: "Successful",
            interrupted_run["id"]: "Successful",
            paused_run["id"]: "Successful",
        },
        timeout=TIMEOUT_SECONDS,
    )
    wait_for_all_robot_statuses(
        backend_url,
        {robot.name: "Home" for robot in LOCKED_DOWN_ROBOTS},
        timeout=TIMEOUT_SECONDS,
    )
    for robot in (idle, on_mission, paused):
        operator_on_plant_to_be_locked_down.expect_robot_status(robot, "Home")
