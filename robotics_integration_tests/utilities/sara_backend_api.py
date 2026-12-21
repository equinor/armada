import time
from collections import Counter
from datetime import datetime, timedelta

import requests
from loguru import logger
from requests import Response

from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.authentication import (
    retrieve_access_token_for_integration_tests_app,
)


def _add_headers() -> dict[str, str]:
    access_token: str = retrieve_access_token_for_integration_tests_app(
        settings.SARA_SCOPE
    )
    headers = {"Authorization": f"Bearer {access_token}"}
    return headers


def _list_database_entries(backend_url: str, request_path: str) -> list[dict]:
    logger.info(f"Listing database entries for path: {backend_url}/{request_path}")
    response: Response = requests.get(
        f"{backend_url}/{request_path}", headers=_add_headers(), timeout=10
    )
    response.raise_for_status()
    return response.json()


def wait_for_sara_to_be_responsive(sara_url: str, timeout: int = 60) -> None:
    start_time: datetime = datetime.now()
    while True:
        if datetime.now() - start_time > timedelta(seconds=timeout):
            raise RuntimeError(
                f"Sara was not responsive within the given timeout {timeout} seconds"
            )

        try:
            analysis_groups: list[dict] = _list_database_entries(
                backend_url=sara_url, request_path="api/analysis-group"
            )
        except requests.RequestException as e:
            logger.warning(
                f"Backend is not responsive yet, will retry until timeout... Exception: {e}"
            )
            time.sleep(1)
            continue

        if len(analysis_groups) >= 0:
            logger.info("Sara is responsive")
            return


class SaraInspectionApi:
    def __init__(self, base_url: str):
        self.base_url = base_url

    def _get(self, path: str, **kwargs) -> Response:
        response = requests.get(
            f"{self.base_url}/api/{path}",
            headers=_add_headers(),
            timeout=10,
            **kwargs,
        )
        response.raise_for_status()
        return response

    def wait_for_mission_records(
        self,
        installation: str,
        expected_tasks: dict[str, dict[str, str]],
        timeout: float = 120,
    ) -> dict[str, dict[str, dict]]:
        """Check exact task IDs and tags per mission; an empty map expects no records."""
        expected = {
            mission_id: Counter(tasks.items())
            for mission_id, tasks in expected_tasks.items()
        }
        deadline = time.monotonic() + timeout
        observed: dict[str, Counter] = {}
        check_absence = any(not tasks for tasks in expected_tasks.values())
        previous_match = False
        while time.monotonic() < deadline:
            records: dict[str, list[dict]] = {mid: [] for mid in expected}
            page_number = 1
            while time.monotonic() < deadline:
                try:
                    page = self._get(
                        "inspection-record",
                        params={
                            "InstallationCode": installation,
                            "PageNumber": page_number,
                        },
                    ).json()
                except requests.RequestException as error:
                    raise AssertionError(
                        f"SARA inspection lookup failed for {installation}, missions "
                        f"{list(expected)}: {error}"
                    ) from error
                for record in page["items"]:
                    if record["flotillaMissionId"] in records:
                        assert (
                            record["installationCode"].casefold()
                            == installation.casefold()
                        )
                        records[record["flotillaMissionId"]].append(record)
                if page_number >= page["totalPages"]:
                    break
                page_number += 1
            else:
                break
            observed = {
                mid: Counter((r["inspectionId"], r["tag"]) for r in items)
                for mid, items in records.items()
            }
            if any(observed[mid] - expected[mid] for mid in expected):
                raise AssertionError(
                    f"Unexpected or duplicate SARA inspections for {installation}: "
                    f"expected {expected}, observed {observed}"
                )
            matches = observed == expected
            if matches and (not check_absence or previous_match):
                return {
                    mid: {r["inspectionId"]: r for r in items}
                    for mid, items in records.items()
                }
            previous_match = matches
            time.sleep(1)
        raise AssertionError(
            f"SARA inspections for {installation}: expected {expected}, observed {observed}"
        )

    def wait_for_analysis_success(
        self, inspection_id: str, analysis_type: str, timeout: float = 180
    ) -> tuple[dict, dict, dict]:
        deadline = time.monotonic() + timeout
        observed = []
        while time.monotonic() < deadline:
            record = self._get(
                f"inspection-record/inspection-id/{inspection_id}"
            ).json()
            analyses = record["analyses"]
            if not analyses:
                time.sleep(1)
                continue
            types = [a["analysisType"] for a in analyses]
            assert types == [
                analysis_type
            ], f"SARA inspection {inspection_id} expected {analysis_type}, got {types}"
            analysis = analyses[0]
            observed = [
                (r["id"], r["runNumber"], r["status"]) for r in analysis["runs"]
            ]
            run = max(analysis["runs"], key=lambda r: r["runNumber"], default=None)
            if run:
                if run["status"] == "Succeeded":
                    return record, analysis, run
                if run["status"] in {"Skipped", "Failed"}:
                    errors = [
                        (w["workflowType"], w["status"], w["errorMessage"])
                        for w in run["workflows"]
                    ]
                    raise AssertionError(
                        f"SARA inspection {inspection_id} reached {run['status']}, "
                        f"expected Succeeded: {errors}"
                    )
            time.sleep(1)
        raise AssertionError(
            f"SARA inspection {inspection_id} expected a successful {analysis_type} run; "
            f"observed (id, number, status): {observed}"
        )
