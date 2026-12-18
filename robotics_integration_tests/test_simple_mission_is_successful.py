from typing import Dict

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.isar import IsarRobot, RobotConfig
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.ui.flotilla import FlotillaUser
from robotics_integration_tests.ui.users import HULDRA_OPERATOR
from robotics_integration_tests.utilities.blob_storage import (
    wait_until_all_expected_files_uploaded,
)
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    wait_for_mission_run_of_mission,
    wait_for_mission_run_status,
    wait_for_robot_status,
)
from robotics_integration_tests.utilities.sara_backend_api import (
    wait_for_sara_log_count,
    wait_for_sara_logs,
)

# Logged by SARA's MQTT handler when triggering an inspection record's
# analyses throws.
SARA_ANALYSIS_TRIGGER_FAILED_LOG = (
    "Error occurred while triggering analyses for InspectionId"
)

ROSTER = [RobotConfig(name="Placebot")]


def test_simple_mission_with_three_tags_is_successful(
    armada_with_robot_roster,
    sign_in_to_flotilla,
) -> None:
    armada: Armada = armada_with_robot_roster(ROSTER)
    backend_url: str = armada.flotilla_backend.backend_url
    robot: IsarRobot = armada.robots[ROSTER[0].name]
    operator: FlotillaUser = sign_in_to_flotilla(HULDRA_OPERATOR)
    mission = create_dummy_mission(backend_url, robot.installation_code)
    operator.schedule_mission(mission, robot)
    mission_run: Dict = wait_for_mission_run_of_mission(backend_url, mission["id"])
    operator.expect_mission_status(robot, "Ongoing")

    wait_for_mission_run_status(
        backend_url=backend_url,
        mission_run_id=mission_run["id"],
        expected_status="Successful",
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

    # There is no Argo in the test environment, so submitting the analysis
    # throws and SARA logs once per inspection record that requested one.
    # SARA does not log per workflow type, so this cannot assert on the
    # anonymizer specifically.
    wait_for_sara_logs(
        container=armada.sara.container,
        log_message=SARA_ANALYSIS_TRIGGER_FAILED_LOG,
    )

    # SARA runs only the analyses a mission explicitly asks for; there is no
    # default analysis by file extension. Wait until every inspection result
    # has been ingested, then assert that only the tasks requesting an analysis
    # triggered one.
    wait_for_sara_log_count(
        container=armada.sara.container,
        log_message="Created inspection record with InspectionId",
        expected_count=len(mission_run.get("tasks")),
    )
    wait_for_sara_log_count(
        container=armada.sara.container,
        log_message=SARA_ANALYSIS_TRIGGER_FAILED_LOG,
        expected_count=len(mission_run.get("tasks")),
    )
