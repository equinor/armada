from datetime import datetime
from typing import Dict

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.isar import IsarRobot, RobotConfig
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    get_mission_run_by_id,
    schedule_mission_over_api,
    wait_for_all_mission_run_statuses,
    wait_for_mission_run_status,
)

ROSTER = [RobotConfig(name="SequentialMissions", task_duration_in_seconds=15)]
TIMEOUT_SECONDS = 240


def test_missions_for_one_robot_run_in_queue_order(armada_with_robot_roster) -> None:
    armada: Armada = armada_with_robot_roster(ROSTER)
    robot: IsarRobot = armada.robots[ROSTER[0].name]
    backend_url = armada.flotilla_backend.backend_url

    mission = create_dummy_mission(backend_url, robot.installation_code)
    first_run: Dict = schedule_mission_over_api(
        backend_url, robot.robot_id, mission["id"]
    )
    first_id: str = first_run["id"]
    wait_for_mission_run_status(
        backend_url, first_id, "Ongoing", timeout=TIMEOUT_SECONDS
    )

    mission = create_dummy_mission(backend_url, robot.installation_code)
    second_run: Dict = schedule_mission_over_api(
        backend_url, robot.robot_id, mission["id"]
    )
    second_id: str = second_run["id"]
    assert first_id != second_id
    queued_run = get_mission_run_by_id(backend_url, second_id)
    assert queued_run["status"] == "Queued", queued_run
    assert queued_run.get("startTime") is None, queued_run
    assert get_mission_run_by_id(backend_url, first_id)["status"] == "Ongoing"

    completed_runs = wait_for_all_mission_run_statuses(
        backend_url,
        {first_id: "Successful", second_id: "Successful"},
        timeout=TIMEOUT_SECONDS,
    )
    first_end = completed_runs[first_id].get("endTime")
    second_start = completed_runs[second_id].get("startTime")
    assert first_end and second_start, (
        f"Missing run timestamps: run {first_id} ended at {first_end!r}, "
        f"run {second_id} started at {second_start!r}"
    )
    assert datetime.fromisoformat(first_end) <= datetime.fromisoformat(second_start), (
        f"Run {second_id} started at {second_start} before run {first_id} "
        f"finished at {first_end}"
    )
