from typing import Dict

from loguru import logger

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.isar import IsarRobot, RobotConfig
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.ui.flotilla import FlotillaUser
from robotics_integration_tests.ui.users import HULDRA_OPERATOR, HULDRA_READER
from robotics_integration_tests.utilities.authentication_assertions import (
    assert_cannot_pause_mission,
    assert_user_token_cannot_pause_mission,
)
from robotics_integration_tests.utilities.blob_storage import (
    wait_until_all_expected_files_uploaded,
)
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    get_mission_run_by_id,
    wait_for_mission_run_of_mission,
    wait_for_mission_run_status,
    wait_for_robot_status,
    wait_for_second_task_status_of_mission_run,
)
from robotics_integration_tests.utilities.sara_backend_api import SaraInspectionApi

# The unauthorised attempts are made in a browser, between the second task
# starting and the operator pausing, and take several seconds.
TASK_DURATION_THAT_LEAVES_TIME_TO_INTERFERE_SECONDS = 15.0
TIMEOUT_SECONDS = 180

ROSTER = [
    RobotConfig(
        name="Placebot",
        task_duration_in_seconds=TASK_DURATION_THAT_LEAVES_TIME_TO_INTERFERE_SECONDS,
    )
]


def test_simple_mission_pausing_and_resuming_successfully(
    armada_with_robot_roster,
    sign_in_to_flotilla,
) -> None:
    armada: Armada = armada_with_robot_roster(ROSTER)
    backend_url: str = armada.flotilla_backend.backend_url
    robot: IsarRobot = armada.robots[ROSTER[0].name]
    operator: FlotillaUser = sign_in_to_flotilla(HULDRA_OPERATOR)
    # Sees the plant, but has no role to operate its robots with.
    reader: FlotillaUser = sign_in_to_flotilla(HULDRA_READER, may_operate=False)
    mission = create_dummy_mission(backend_url, robot.installation_code)
    operator.schedule_mission(mission, robot)
    mission_run: Dict = wait_for_mission_run_of_mission(backend_url, mission["id"])
    mission_run_id: str = mission_run["id"]

    wait_for_second_task_status_of_mission_run(
        backend_url=backend_url,
        mission_run_id=mission_run_id,
        expected_status="InProgress",
    )

    # In the frontend, where the reader is offered the same pause button as
    # the operator, and then straight at the API.
    reader.reload()
    reader.pause_mission(robot)
    assert_user_token_cannot_pause_mission(
        armada=armada,
        robot=robot,
        token=reader.access_token(settings.FLOTILLA_SCOPE),
        username=reader.user.username,
    )
    assert_cannot_pause_mission(armada=armada, robot=robot)

    # Assert "not Paused" rather than "is Ongoing" to avoid racing normal mission
    # progress; the property under test is that the rejected calls had no effect.
    status_after_unauthorised_attempts: str = get_mission_run_by_id(
        backend_url=backend_url,
        mission_run_id=mission_run_id,
    ).get("status")
    assert (
        status_after_unauthorised_attempts != "Paused"
    ), f"An unauthorised caller managed to pause the mission run {mission_run_id}"

    operator.pause_mission(robot)
    logger.info(f"Paused mission run {mission_run_id} on robot {robot.name}")

    wait_for_mission_run_status(
        backend_url=backend_url,
        mission_run_id=mission_run_id,
        expected_status="Paused",
    )
    operator.expect_mission_status(robot, "Paused")

    operator.resume_mission(robot)
    logger.info(f"Resumed mission run {mission_run_id} on robot {robot.name}")

    wait_for_mission_run_status(
        backend_url=backend_url,
        mission_run_id=mission_run_id,
        expected_status="Ongoing",
    )

    completed_mission = wait_for_mission_run_status(
        backend_url=backend_url,
        mission_run_id=mission_run_id,
        expected_status="Successful",
        timeout=TIMEOUT_SECONDS,
    )

    wait_until_all_expected_files_uploaded(
        container_name=robot.installation_code.lower(),
        connection_string=armada.armada_storage.azurite_containers.get(
            settings.SARA_RAW_STORAGE_CONTAINER
        ).host_connection_string,
        expected_file_count=len(mission_run.get("tasks")),
    )

    wait_for_robot_status(
        backend_url=backend_url,
        robot_name=robot.name,
        expected_status="Home",
    )
    operator.expect_robot_status(robot, "Home")

    SaraInspectionApi(armada.sara.backend_url).wait_for_mission_records(
        robot.installation_code,
        {
            mission_run_id: {
                task["id"]: task["tagId"] for task in completed_mission["tasks"]
            }
        },
    )
