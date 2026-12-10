import time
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

    def _request(self, method: str, path: str, **kwargs) -> Response:
        response = requests.request(
            method,
            f"{self.base_url}/api/{path}",
            headers=_add_headers(),
            timeout=10,
            **kwargs,
        )
        response.raise_for_status()
        return response

    def wait_for_mission_records(
        self, mission_id: str, installation: str, tags: set[str], timeout: float = 120
    ) -> dict[str, dict]:
        deadline = time.monotonic() + timeout
        records: list[dict] = []
        while time.monotonic() < deadline:
            page_number = 1
            records = []
            while True:
                page = self._request(
                    "GET",
                    "inspection-record",
                    params={
                        "InstallationCode": installation,
                        "PageNumber": page_number,
                    },
                ).json()
                records.extend(
                    record
                    for record in page["items"]
                    if record["flotillaMissionId"] == mission_id
                )
                if page_number >= page["totalPages"]:
                    break
                page_number += 1
            by_tag = {record["tag"]: record for record in records}
            if tags <= by_tag.keys():
                assert (
                    len(records) == len(tags) and by_tag.keys() == tags
                ), by_tag.keys()
                return by_tag
            time.sleep(1)
        raise AssertionError(
            f"SARA mission {mission_id} expected tags {tags}, "
            f"found {[record['tag'] for record in records]}"
        )

    def wait_for_run(
        self, inspection_id: str, status: str, *, after: int = 0, timeout: float = 180
    ) -> tuple[dict, dict, dict]:
        deadline = time.monotonic() + timeout
        observed = []
        while time.monotonic() < deadline:
            record = self._request(
                "GET", f"inspection-record/inspection-id/{inspection_id}"
            ).json()
            analyses = [
                a for a in record["analyses"] if a["analysisType"] == "Fencilla"
            ]
            assert len(analyses) == 1, record["analyses"]
            analysis = analyses[0]
            observed = [
                (r["id"], r["runNumber"], r["status"]) for r in analysis["runs"]
            ]
            run = max(analysis["runs"], key=lambda r: r["runNumber"], default=None)
            if run and run["runNumber"] > after:
                if run["status"] == status:
                    return record, analysis, run
                if run["status"] in {"Succeeded", "Skipped", "Failed"}:
                    errors = [
                        (w["workflowType"], w["status"], w["errorMessage"])
                        for w in run["workflows"]
                    ]
                    raise AssertionError(
                        f"SARA inspection {inspection_id} reached {run['status']}, "
                        f"expected {status}: {errors}"
                    )
            time.sleep(1)
        raise AssertionError(
            f"SARA inspection {inspection_id} expected {status} after run {after}; "
            f"observed (id, number, status): {observed}"
        )

    def retry(self, workflow_id: str) -> None:
        response = self._request("POST", f"workflow/id/{workflow_id}/retry")
        assert response.status_code == 202, response.text
