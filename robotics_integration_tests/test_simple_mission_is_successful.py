from typing import Dict

import pytest

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.argo import Argo
from robotics_integration_tests.custom_containers.isar import IsarRobot, RobotConfig
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.blob_storage import (
    wait_until_all_expected_files_uploaded,
)
from robotics_integration_tests.utilities.flotilla_backend_api import (
    schedule_dummy_mission,
    wait_for_mission_run_status,
    wait_for_robot_status,
)
from robotics_integration_tests.utilities.sara_analysis_assertions import (
    assert_fencilla_results_and_artifacts,
)
from robotics_integration_tests.utilities.sara_backend_api import SaraInspectionApi

ROSTER = [RobotConfig(name="Placebot")]


@pytest.mark.sara_argo
def test_simple_mission_with_three_tags_is_successful(
    armada_with_robot_roster,
    argo_environment: Argo | None,
) -> None:
    assert argo_environment is not None, "This mission requires the SARA Argo fixture"
    armada: Armada = armada_with_robot_roster(ROSTER)
    robot: IsarRobot = armada.robots[ROSTER[0].name]
    mission_run: Dict = schedule_dummy_mission(
        armada.flotilla_backend.backend_url, robot
    )

    mission_run = wait_for_mission_run_status(
        backend_url=armada.flotilla_backend.backend_url,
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
        backend_url=armada.flotilla_backend.backend_url,
        robot_name=robot.name,
        expected_status="Home",
    )

    sara = SaraInspectionApi(armada.sara.backend_url)
    tasks = {task["id"]: task["tagId"] for task in mission_run["tasks"]}
    records = sara.wait_for_mission_records(
        robot.installation_code, {mission_run["id"]: tasks}
    )[mission_run["id"]]
    assert {
        record["tag"]: [a["analysisType"] for a in record["analyses"]]
        for record in records.values()
    } == {
        "57-2030DC": ["Fencilla"],
        "13-2036PT": ["Fencilla"],
        "65-2015OH": ["Anonymize"],
    }

    assert_fencilla_results_and_artifacts(
        armada,
        argo_environment,
        sara,
        [
            inspection_id
            for inspection_id, record in records.items()
            if record["tag"] in {"57-2030DC", "13-2036PT"}
        ],
    )
