import time
from datetime import datetime
from typing import Dict

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.isar import IsarRobot, RobotConfig
from robotics_integration_tests.utilities.flotilla_backend_api import (
    create_dummy_mission,
    get_mission_run_by_id,
    schedule_mission_over_api,
    wait_for_all_mission_run_statuses,
    wait_for_mission_run_of_mission,
    wait_for_mission_run_status,
    wait_for_second_task_status_of_mission_run,
)

ROSTER = [RobotConfig(name="RestartDuringMission", task_duration_in_seconds=20)]
TIMEOUT_SECONDS = 240
RESTART_REASON = "Isar restarted during mission"


def _wait_for_restart_abort(backend_url: str, run_id: str) -> None:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while True:
        run = get_mission_run_by_id(backend_url, run_id)
        # Flotilla stores the status and the reason in separate updates.
        if run["status"] == "Aborted" and run.get("statusReason") == RESTART_REASON:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"Run {run_id} was not aborted for the ISAR restart: "
                f"status={run['status']!r}, reason={run.get('statusReason')!r}"
            )
        time.sleep(1)


def test_isar_restart_aborts_active_run_retries_queue_and_accepts_new_mission(
    armada_with_robot_roster,
) -> None:
    armada: Armada = armada_with_robot_roster(ROSTER)
    robot: IsarRobot = armada.robots[ROSTER[0].name]
    backend_url = armada.flotilla_backend.backend_url
    mission = create_dummy_mission(backend_url, robot.installation_code)
    queued_mission_ids = [
        create_dummy_mission(backend_url, robot.installation_code)["id"]
        for _ in range(2)
    ]
    interrupted_run: Dict = schedule_mission_over_api(
        backend_url, robot.robot_id, mission["id"]
    )

    wait_for_second_task_status_of_mission_run(
        backend_url, interrupted_run["id"], "InProgress", timeout=TIMEOUT_SECONDS
    )
    queued_runs = {}
    for mission_id in queued_mission_ids:
        run = schedule_mission_over_api(backend_url, robot.robot_id, mission_id)
        queued_runs[mission_id] = run["id"]
    for run_id in queued_runs.values():
        run = get_mission_run_by_id(backend_url, run_id)
        assert run["status"] == "Queued", run
        assert run.get("startTime") is None, run
    assert (
        get_mission_run_by_id(backend_url, interrupted_run["id"])["status"] == "Ongoing"
    )
    robot.container.get_wrapped_container().restart()
    _wait_for_restart_abort(backend_url, interrupted_run["id"])

    replacement_ids = {}
    for mission_id, previous_id in queued_runs.items():
        replacement = wait_for_mission_run_of_mission(
            backend_url,
            mission_id,
            timeout=TIMEOUT_SECONDS,
            previous_run_id=previous_id,
        )
        replacement_ids[mission_id] = replacement["id"]

    completed = wait_for_all_mission_run_statuses(
        backend_url,
        {run_id: "Successful" for run_id in replacement_ids.values()},
        timeout=TIMEOUT_SECONDS,
    )
    first, second = (completed[replacement_ids[mid]] for mid in queued_mission_ids)
    assert datetime.fromisoformat(first["endTime"]) <= datetime.fromisoformat(
        second["startTime"]
    ), (first, second)

    mission = create_dummy_mission(backend_url, robot.installation_code)
    next_run: Dict = schedule_mission_over_api(
        backend_url, robot.robot_id, mission["id"]
    )
    assert next_run["id"] != interrupted_run["id"]
    wait_for_mission_run_status(
        backend_url, next_run["id"], "Successful", timeout=TIMEOUT_SECONDS
    )
    assert (
        get_mission_run_by_id(backend_url, interrupted_run["id"])["status"] == "Aborted"
    )
    for mission_id, replacement_id in replacement_ids.items():
        assert (
            wait_for_mission_run_of_mission(backend_url, mission_id)["id"]
            == replacement_id
        )
