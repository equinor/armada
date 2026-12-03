import time
from datetime import datetime, timedelta
from typing import Dict, List, Tuple

import requests
from loguru import logger
from requests import Response

from robotics_integration_tests.custom_containers.isar import IsarRobot
from robotics_integration_tests.custom_containers.stream_logging_docker_container import (
    StreamLoggingDockerContainer,
)
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.authentication import (
    retrieve_access_token_for_integration_tests_app,
)

# SARA only runs the analyses a mission explicitly asks for; there is no
# default-analysis-by-file-extension fallback. The dummy mission therefore
# requests one analysis type on some tasks and none on others, so the suite
# covers both branches. Flotilla maps this to the SARA analysis "fencilla"
# (IsarMissionDefinition.ToSaraAnalysisKeys), whose workflow chain begins with
# the anonymizer.
DUMMY_MISSION_ANALYSIS_TYPE = "Fencilla"
# Number of tasks in the dummy mission that request an analysis.


def _add_headers() -> Dict[str, str]:
    access_token: str = retrieve_access_token_for_integration_tests_app(
        settings.FLOTILLA_SCOPE
    )
    headers = {"Authorization": f"Bearer {access_token}"}
    return headers


def _assert_request_succeeded(
    response: Response, description: str, payload: Dict | None = None
) -> None:
    """Fail with the problem details Flotilla answered with.

    Flotilla puts the reason in a ProblemDetails body, so surfacing it is the
    difference between a debuggable failure and a bare status code.
    """
    if response.ok:
        return

    try:
        problem = response.json()
    except Exception:
        problem = None
    request_payload: str = (
        f"Request payload:\n{payload}\n" if payload is not None else ""
    )
    raise AssertionError(
        f"{description} failed: {response.request.method} {response.url} "
        f"returned {response.status_code}\n"
        f"{request_payload}"
        f"Response headers: {dict(response.headers)}\n"
        f"Response body:\n{response.text}\n"
        f"Parsed JSON (if any):\n{problem}"
    )


def _list_database_entries(backend_url: str, request_path: str) -> List[Dict]:
    logger.info(f"Listing database entries for path: {backend_url}/{request_path}")
    response: Response = requests.get(
        f"{backend_url}/{request_path}", headers=_add_headers()
    )
    response.raise_for_status()
    return response.json()


def get_inspection_area_id_for_installation(backend_url: str, installation_code: str):
    response: Response = requests.get(
        f"{backend_url}/inspectionAreas/installation/{installation_code}",
        headers=_add_headers(),
    )
    response.raise_for_status()
    inspection_areas_for_installation: List[Dict] = response.json()
    inspection_area_id: str = inspection_areas_for_installation[0]["id"]
    return inspection_area_id


def set_current_inspection_area_for_robot(
    backend_url: str, inspection_area_id: str, robot_id: str
):
    response: Response = requests.patch(
        f"{backend_url}/robots/{robot_id}/currentInspectionArea/{inspection_area_id}",
        headers=_add_headers(),
    )
    response.raise_for_status()


def get_dummy_mission_payload_with_installation(
    installation_code: str,
) -> Dict:
    """Three image tasks, two of which request an analysis.

    The third task deliberately requests no analysis: SARA runs only the
    analyses a mission asks for, so that task must not produce an Analysis.
    """
    return {
        "tasks": [
            {
                "tagId": "57-2030DC",
                "description": "Center of valve",
                "robotPose": {
                    "position": {"x": 82.03125, "y": 289.04297, "z": 29.402},
                    "orientation": {"x": 0, "y": 1, "z": 0, "w": 1.5707964},
                },
                "targetPosition": {"x": 112.252, "y": 284.027, "z": 29.779},
                "analysisTypes": [DUMMY_MISSION_ANALYSIS_TYPE],
                "sensorType": "Image",
            },
            {
                "tagId": "13-2036PT",
                "description": "STID Tag Position",
                "robotPose": {
                    "position": {"x": 94.74, "y": 296.157, "z": 29.401},
                    "orientation": {"x": 0, "y": 1, "z": 0, "w": 3.1415927},
                },
                "targetPosition": {"x": 295.62, "y": 95.589, "z": 29.767},
                "analysisTypes": [DUMMY_MISSION_ANALYSIS_TYPE],
                "sensorType": "Image",
            },
            {
                "tagId": "65-2015OH",
                "description": "STID Tag Position",
                "robotPose": {
                    "position": {"x": 103.048, "y": 298.45, "z": 29.401},
                    "orientation": {"x": 0, "y": 1, "z": 0, "w": 1.5707964},
                },
                "targetPosition": {"x": 299.888, "y": 103.245, "z": 29.7},
                "analysisTypes": [],
                "sensorType": "Image",
            },
        ],
        "name": "Three valves on Mezzanine Deck",
        "installationCode": installation_code,
    }


def create_mission(backend_url: str, payload: Dict) -> Dict:
    try:
        response: Dict = call_create_mission(
            backend_url=backend_url,
            payload=payload,
        )
        return response
    except Exception as e:
        logger.exception(f"Failed to create mission")
        raise e


def call_create_mission(backend_url: str, payload: Dict) -> Dict:
    response: Response = requests.post(
        f"{backend_url}/missions/definitions",
        json=payload,
        headers=_add_headers(),
    )
    _assert_request_succeeded(response, "Creating mission", payload)
    return response.json()


def schedule_mission(backend_url: str, robot_id: str, mission_id: str) -> Dict:
    try:
        response: Dict = call_schedule_mission(
            backend_url=backend_url,
            robot_id=robot_id,
            mission_id=mission_id,
        )
        return response
    except Exception as e:
        logger.exception(f"Failed to schedule mission")
        raise e


def call_schedule_mission(backend_url: str, robot_id: str, mission_id: str) -> Dict:
    payload: Dict = {
        "robotId": robot_id,
    }
    response: Response = requests.post(
        f"{backend_url}/missions/schedule/{mission_id}",
        json=payload,
        headers=_add_headers(),
    )
    _assert_request_succeeded(response, "Scheduling mission", payload)
    return response.json()


def get_robot_by_name(backend_url: str, name: str) -> Dict:
    response: Response = requests.get(
        f"{backend_url}/robots",
        headers=_add_headers(),
    )
    response.raise_for_status()

    robots: List[Dict] = response.json()

    for robot in robots:
        if robot.get("name") == name:
            return robot
    raise RuntimeError(f"Robot with name '{name}' not found")


def is_robot_status(backend_url: str, robot_name: str, expected_status: str) -> bool:
    robot: Dict = get_robot_by_name(backend_url=backend_url, name=robot_name)
    current_status: str = robot.get("status")
    if current_status != expected_status:
        return False
    return True


def get_mission_run_by_id(backend_url: str, mission_run_id: str) -> Dict:
    response: Response = requests.get(
        f"{backend_url}/missions/runs/{mission_run_id}",
        headers=_add_headers(),
    )
    response.raise_for_status()
    return response.json()


def is_mission_run_status(
    backend_url: str, mission_run_id: str, expected_status: str
) -> bool:
    mission_run: Dict = get_mission_run_by_id(
        backend_url=backend_url, mission_run_id=mission_run_id
    )
    current_status: str = mission_run.get("status")
    if current_status != expected_status:
        return False
    return True


def add_plant_to_database(
    backend_url: str, installation_code: str, name: str, plant_code: str
):
    response: Response = requests.post(
        f"{backend_url}/plants",
        json={
            "installationCode": installation_code,
            "plantCode": plant_code,
            "name": name,
        },
        headers=_add_headers(),
    )
    response.raise_for_status()


def add_inspection_area_to_database(
    backend_url: str, installation_code: str, name: str, plant_code: str, polygon: Dict
):
    response: Response = requests.post(
        f"{backend_url}/inspectionAreas",
        json={
            "installationCode": installation_code,
            "plantCode": plant_code,
            "name": name,
            "areaPolygon": polygon,
        },
        headers=_add_headers(),
    )
    response.raise_for_status()


def add_installation_to_database(
    backend_url: str, installation_code: str, name: str
) -> None:
    response: Response = requests.post(
        f"{backend_url}/installations",
        json={"installationCode": installation_code, "name": name},
        headers=_add_headers(),
    )
    response.raise_for_status()


def wait_for_backend_to_be_responsive(backend_url: str, timeout: int = 60) -> None:
    start_time: datetime = datetime.now()
    while True:
        if datetime.now() - start_time > timedelta(seconds=timeout):
            raise RuntimeError(
                f"Backend was not responsive within the given timeout {timeout} seconds"
            )

        try:
            installations: List[Dict] = _list_database_entries(
                backend_url=backend_url, request_path="installations"
            )
        except Exception as e:
            logger.warning(
                f"Backend is not responsive yet, will retry until timeout... Exception: {e}"
            )
            time.sleep(1)
            continue

        if len(installations) >= 0:
            logger.info("Backend is responsive")
            return


# Populate default installations
default_installations: List[Tuple[str, str]] = [
    ("HUA", "Huldra"),
    ("KAA", "Kårstø"),
    ("NLS", "Northern Lights"),
]

# Populate default plants
default_plants: List[Tuple[str, str, str]] = [
    ("HUA", "HUA", "Huldra"),
    ("KAA", "KAA", "Kårstø"),
    ("NLS", "NLS", "Northern Lights"),
]

default_area_polygon = {
    "zmin": 0,
    "zmax": 10000000,
    "positions": [
        {
            "x": 0,
            "y": 0,
        },
        {
            "x": 0,
            "y": 10000000,
        },
        {
            "x": 10000000,
            "y": 0,
        },
        {
            "x": 10000000,
            "y": 10000000,
        },
    ],
}

# Populate default inspection areas
default_inspection_areas: List[Tuple[str, str, str, Dict]] = [
    ("HUA", "HUA", "Huldra Area", default_area_polygon),
    ("KAA", "KAA", "Kårstø Area", default_area_polygon),
    ("NLS", "NLS", "Northern Lights Area", default_area_polygon),
]


def populate_database_with_minimum_models(backend_url: str) -> None:
    for installation_code, name in default_installations:
        add_installation_to_database(
            backend_url=backend_url, installation_code=installation_code, name=name
        )

    for plant_code, installation_code, name in default_plants:
        add_plant_to_database(
            backend_url=backend_url,
            installation_code=installation_code,
            name=name,
            plant_code=plant_code,
        )

    for installation_code, plant_code, name, polygon in default_inspection_areas:
        add_inspection_area_to_database(
            backend_url=backend_url,
            installation_code=installation_code,
            name=name,
            plant_code=plant_code,
            polygon=polygon,
        )


def wait_for_database_to_be_populated(backend_url: str, timeout: int = 60) -> None:
    start_time: datetime = datetime.now()
    while True:
        if datetime.now() - start_time > timedelta(seconds=timeout):
            raise RuntimeError(
                f"Database is not populated within the given timeout {timeout} seconds"
            )

        try:
            installations: List[Dict] = _list_database_entries(
                backend_url=backend_url, request_path="installations"
            )
            plants: List[Dict] = _list_database_entries(
                backend_url=backend_url, request_path="plants"
            )
            inspection_areas: List[Dict] = _list_database_entries(
                backend_url=backend_url, request_path="inspectionAreas"
            )
        except Exception:
            logger.warning(
                "Database has not been populated yet, will retry until timeout..."
            )
            time.sleep(1)
            continue

        if (
            len(installations) == len(default_installations)
            and len(plants) == len(default_plants)
            and len(inspection_areas) == len(default_inspection_areas)
        ):
            logger.info(
                "Database has been populated with default installations, plants and inspection areas"
            )
            return


def wait_for_robot_to_be_registered(
    backend_url: str, isar_id: str, timeout: int = 180
) -> Dict:
    """Wait for Flotilla to register the robot that ISAR announces over MQTT.

    ISAR repeats its robot information every 30 seconds, so the default timeout
    leaves room for several announcements.
    """
    deadline: float = time.monotonic() + timeout
    while True:
        try:
            response: Response = requests.get(
                f"{backend_url}/robots", headers=_add_headers(), timeout=30
            )
            response.raise_for_status()
            for robot in response.json():
                if robot.get("isarId") == isar_id:
                    logger.info(
                        f"Robot '{robot.get('name')}' with ISAR ID {isar_id} is registered"
                    )
                    return robot
        except requests.RequestException as e:
            logger.warning(f"Failed to list robots, will retry... Exception: {e}")

        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"No robot with ISAR ID {isar_id} was registered in Flotilla within "
                f"{timeout} seconds. Flotilla registers a robot when ISAR announces "
                f"itself on the robot info MQTT topic."
            )
        time.sleep(1)


def find_registered_robot_in_flotilla(
    backend_url: str, robot_container: StreamLoggingDockerContainer
) -> Tuple[str, str]:
    """Find the robot Flotilla registered over MQTT and assign its inspection area.

    Does not wait for the robot to come online, so that the robots of a test
    can boot side by side.
    """
    env = robot_container.env
    installation_code_for_robot: str = env["ISAR_PLANT_SHORT_NAME"]
    robot_id: str = wait_for_robot_to_be_registered(
        backend_url=backend_url, isar_id=env["ISAR_ISAR_ID"]
    )["id"]

    inspection_area_id: str = get_inspection_area_id_for_installation(
        backend_url=backend_url,
        installation_code=installation_code_for_robot,
    )

    set_current_inspection_area_for_robot(
        backend_url=backend_url,
        inspection_area_id=inspection_area_id,
        robot_id=robot_id,
    )
    wait_for_inspection_area_to_be_updated_on_robot(
        backend_url=backend_url, robot_id=robot_id
    )
    return robot_id, installation_code_for_robot


def wait_for_inspection_area_to_be_updated_on_robot(
    backend_url: str, robot_id: str, timeout: int = 60
) -> None:
    start_time: datetime = datetime.now()
    while True:
        if datetime.now() - start_time > timedelta(seconds=timeout):
            raise RuntimeError(
                f"Inspection area on robot {robot_id} is not updated within the given timeout {timeout} seconds"
            )

        try:
            robot: Dict = requests.get(
                f"{backend_url}/robots/{robot_id}",
                headers=_add_headers(),
            ).json()
        except Exception:
            logger.warning(
                f"Failed to retrieve robot with ID {robot_id}, will retry until timeout..."
            )
            time.sleep(1)
            continue

        if robot.get("currentInspectionAreaId") is not None:
            logger.info(
                f"Inspection area on robot {robot_id} has been updated to {robot.get('currentInspectionArea')}"
            )
            return
        else:
            logger.info(f"Inspection area on robot {robot_id} is not updated yet")
            time.sleep(1)
            continue


def wait_for_mission_run_status(
    backend_url: str, mission_run_id: str, expected_status: str, timeout: int = 60
) -> Dict:
    return wait_for_all_mission_run_statuses(
        backend_url, {mission_run_id: expected_status}, timeout=timeout
    )[mission_run_id]


def wait_for_second_task_status_of_mission_run(
    backend_url: str, mission_run_id: str, expected_status: str, timeout: int = 60
) -> Dict:
    start_time: datetime = datetime.now()
    while True:
        if datetime.now() - start_time > timedelta(seconds=timeout):
            raise RuntimeError(
                f"Second task in mission with ID '{mission_run_id}' did not reach status '{expected_status}' within the given timeout "
                f"{timeout} seconds"
            )

        try:
            mission_run: Dict = get_mission_run_by_id(
                backend_url=backend_url, mission_run_id=mission_run_id
            )
        except Exception:
            logger.warning(
                f"Failed to retrieve mission run with ID {mission_run_id}, most likely because it has not been written "
                f"to the database yet, will retry..."
            )
            time.sleep(1)
            continue

        tasks: List = mission_run.get("tasks")
        second_task_status: str = tasks[1].get("status")
        if second_task_status == expected_status:
            logger.info(
                f"Second task in mission with ID '{mission_run_id}' has reached expected status '{expected_status}'"
            )
            return tasks[1]
        else:
            logger.info(
                f"Second task in mission run with ID '{mission_run_id}' is in status '{second_task_status}', "
                f"waiting for status '{expected_status}'"
            )
            time.sleep(1)
            continue


def wait_for_robot_status(
    backend_url: str, robot_name: str, expected_status: str, timeout: int = 60
) -> Dict:
    return wait_for_all_robot_statuses(
        backend_url, {robot_name: expected_status}, timeout=timeout
    )[robot_name]


def schedule_dummy_mission(backend_url: str, robot: IsarRobot) -> Dict:
    mission_payload: Dict = get_dummy_mission_payload_with_installation(
        robot.installation_code
    )
    mission: Dict = create_mission(backend_url=backend_url, payload=mission_payload)
    mission_run: Dict = schedule_mission(
        backend_url=backend_url, robot_id=robot.robot_id, mission_id=mission["id"]
    )
    logger.info(
        f"Scheduled mission {mission['id']} with run id {mission_run['id']} "
        f"on robot {robot.name}"
    )
    return mission_run


def wait_for_all_mission_run_statuses(
    backend_url: str,
    mission_run_expectations: Dict[str, str],
    timeout: int = 60,
) -> Dict[str, Dict]:
    """Poll all mission runs in a single loop until each reaches its expected
    status, or *timeout* seconds have elapsed.

    *mission_run_expectations* maps mission-run IDs to their expected status
    strings, e.g. ``{"run-1": "Successful", "run-2": "Failed"}``.

    Returns a dict mapping each mission-run ID to its final mission-run dict.
    """
    remaining: Dict[str, str] = dict(mission_run_expectations)
    results: Dict[str, Dict] = {}
    start_time: datetime = datetime.now()

    while remaining:
        if datetime.now() - start_time > timedelta(seconds=timeout):
            raise RuntimeError(
                f"Mission runs did not reach expected statuses within {timeout}s. "
                f"Still waiting for: {remaining}"
            )

        for mission_run_id, expected_status in list(remaining.items()):
            try:
                mission_run: Dict = get_mission_run_by_id(
                    backend_url=backend_url, mission_run_id=mission_run_id
                )
            except Exception:
                logger.warning(
                    f"Failed to retrieve mission run {mission_run_id}, will retry..."
                )
                continue

            current_status: str = mission_run.get("status")
            if current_status == expected_status:
                logger.info(
                    f"Mission run '{mission_run_id}' reached expected status '{expected_status}'"
                )
                results[mission_run_id] = mission_run
                del remaining[mission_run_id]
            else:
                logger.info(
                    f"Mission run '{mission_run_id}' is in status '{current_status}', "
                    f"waiting for '{expected_status}'"
                )

        if remaining:
            time.sleep(1)

    return results


def wait_for_all_robot_statuses(
    backend_url: str,
    robot_status_expectations: Dict[str, str],
    timeout: int = 60,
) -> Dict[str, Dict]:
    """Poll all robots in a single loop until each reaches its expected status,
    or *timeout* seconds have elapsed.

    *robot_status_expectations* maps robot names to their expected status
    strings, e.g. ``{"RobotA": "Home", "RobotB": "InterventionNeeded"}``.

    Returns a dict mapping each robot name to its final robot dict.
    """
    remaining: Dict[str, str] = dict(robot_status_expectations)
    results: Dict[str, Dict] = {}
    start_time: datetime = datetime.now()

    while remaining:
        if datetime.now() - start_time > timedelta(seconds=timeout):
            raise RuntimeError(
                f"Robots did not reach expected statuses within {timeout}s. "
                f"Still waiting for: {remaining}"
            )

        for robot_name, expected_status in list(remaining.items()):
            try:
                robot: Dict = get_robot_by_name(
                    backend_url=backend_url, name=robot_name
                )
            except Exception:
                logger.warning(
                    f"Failed to retrieve robot '{robot_name}', will retry..."
                )
                continue

            current_status: str = robot.get("status")
            if current_status == expected_status:
                logger.info(
                    f"Robot '{robot_name}' reached expected status '{expected_status}'"
                )
                results[robot_name] = robot
                del remaining[robot_name]
            else:
                logger.info(
                    f"Robot '{robot_name}' is in status '{current_status}', "
                    f"waiting for '{expected_status}'"
                )

        if remaining:
            time.sleep(1)

    return results


def _post_robot_command(url: str, description: str) -> None:
    response: Response = requests.post(url, headers=_add_headers())
    _assert_request_succeeded(response, description)
    logger.info(f"{description} succeeded")


def pause_mission(backend_url: str, robot_id: str) -> None:
    _post_robot_command(
        f"{backend_url}/robots/{robot_id}/pause", f"Pausing mission on robot {robot_id}"
    )


def resume_mission(backend_url: str, robot_id: str) -> None:
    _post_robot_command(
        f"{backend_url}/robots/{robot_id}/resume",
        f"Resuming mission on robot {robot_id}",
    )


def stop_mission(backend_url: str, robot_id: str) -> None:
    _post_robot_command(
        f"{backend_url}/robots/{robot_id}/stop",
        f"Stopping mission on robot {robot_id}",
    )


def set_maintenance_mode(backend_url: str, robot_id: str) -> None:
    _post_robot_command(
        f"{backend_url}/robots/set-maintenance-mode/{robot_id}",
        f"Setting maintenance mode on robot {robot_id}",
    )


def release_maintenance_mode(backend_url: str, robot_id: str) -> None:
    _post_robot_command(
        f"{backend_url}/robots/release-maintenance-mode/{robot_id}",
        f"Releasing robot {robot_id} from maintenance mode",
    )


def send_all_robots_to_lockdown(backend_url: str, installation_code: str) -> None:
    """Trigger lockdown for a whole installation.

    Flotilla has no per-robot lockdown endpoint: lockdown is an installation-wide
    emergency action, which is also how an operator invokes it. Robots on the
    installation each enter lockdown from whatever state they are currently in.
    """
    _post_robot_command(
        f"{backend_url}/emergency-action/{installation_code}"
        "/abort-current-missions-and-send-all-robots-to-safe-zone",
        f"Sending all robots on {installation_code} to lockdown",
    )


def clear_emergency_state(backend_url: str, installation_code: str) -> None:
    """Release a whole installation from lockdown."""
    _post_robot_command(
        f"{backend_url}/emergency-action/{installation_code}/clear-emergency-state",
        f"Clearing emergency state on {installation_code}",
    )
