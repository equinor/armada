import json
import os
from urllib.parse import unquote, urlsplit

import pytest
import requests
from azure.storage.blob import BlobServiceClient

from robotics_integration_tests.armada import Armada
from robotics_integration_tests.custom_containers.argo import (
    ANON_ACCOUNT,
    VIS_ACCOUNT,
    Argo,
)
from robotics_integration_tests.custom_containers.isar import RobotConfig
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.flotilla_backend_api import (
    schedule_dummy_mission,
    wait_for_mission_run_status,
)
from robotics_integration_tests.utilities.sara_backend_api import SaraInspectionApi

pytestmark = [
    pytest.mark.sara_argo,
    pytest.mark.skipif(
        not os.environ.get("ARMADA_ARGO_KUBECONFIG"),
        reason="Run through bash scripts/test_sara_with_argo.sh",
    ),
]

FENCILLA_TAGS = {"57-2030DC", "13-2036PT"}
DEFAULT_TAG = "65-2015OH"
ROBOT = RobotConfig(name="Placebot")


def _run_mission(armada: Armada) -> tuple[SaraInspectionApi, list[dict]]:
    assert armada.flotilla_backend is not None and armada.sara is not None
    robot = armada.robots[ROBOT.name]
    mission_id = schedule_dummy_mission(armada.flotilla_backend.backend_url, robot)[
        "id"
    ]
    mission = wait_for_mission_run_status(
        backend_url=armada.flotilla_backend.backend_url,
        mission_run_id=mission_id,
        expected_status="Successful",
    )
    sara = SaraInspectionApi(armada.sara.backend_url)
    records = sara.wait_for_mission_records(
        mission_id, robot.installation_code, FENCILLA_TAGS | {DEFAULT_TAG}
    )
    assert {tag: r["inspectionId"] for tag, r in records.items()} == {
        task["tagId"]: task["id"] for task in mission["tasks"]
    }
    for tag in FENCILLA_TAGS:
        assert [a["analysisType"] for a in records[tag]["analyses"]] == ["Fencilla"]
    # Flotilla omits the analysis request for the last image, so SARA selects
    # its image default instead of Fencilla.
    assert [a["analysisType"] for a in records[DEFAULT_TAG]["analyses"]] == [
        "Anonymize"
    ]
    return sara, [records[tag] for tag in sorted(FENCILLA_TAGS)]


def _workflows(run: dict) -> list[dict]:
    steps = sorted(run["workflows"], key=lambda w: w["stepNumber"])
    assert [w["workflowType"] for w in steps] == ["anonymizer", "rain-drop", "fencilla"]
    return steps


def _read_blob(armada: Armada, location: dict) -> bytes:
    assert armada.armada_storage is not None
    storage = next(
        s
        for s in armada.armada_storage.azurite_containers.values()
        if s.account == location["storageAccount"]
    )
    with BlobServiceClient.from_connection_string(
        storage.host_connection_string
    ) as client:
        return (
            client.get_blob_client(
                container=location["blobContainer"], blob=location["blobName"]
            )
            .download_blob()
            .readall()
        )


def _artifact(
    armada: Armada, workflow: dict, sas: str, account: str
) -> tuple[dict, bytes]:
    assert armada.armada_storage is not None
    location = json.loads(workflow["resultJson"])["outputBlobStorageLocation"]
    assert location["storageAccount"] == account
    address = urlsplit(sas)
    assert unquote(address.path) == (
        f"/{account}/{location['blobContainer']}/{location['blobName']}"
    )
    storage = next(
        s
        for s in armada.armada_storage.azurite_containers.values()
        if s.account == account
    )
    host_port = storage.container.get_exposed_port(10000)
    download = address._replace(netloc=f"localhost:{host_port}").geturl()
    try:
        response = requests.get(download, timeout=10)
    except requests.RequestException as error:
        raise AssertionError(
            f"Could not download {location['blobName']} from {account}: {type(error).__name__}"
        ) from None
    assert (
        response.status_code == 200
    ), f"Could not download {location['blobName']} from {account}: {response.status_code}"
    return location, response.content


def _assert_fencilla_result(record: dict, analysis: dict, workflow: dict) -> None:
    assert analysis["result"]["analysisType"] == "Fencilla"
    assert analysis["result"]["value"] == "False"
    assert analysis["result"]["confidence"] == pytest.approx(90)
    (result,) = [r for r in record["results"] if r["analysisType"] == "Fencilla"]
    assert result["workflowId"] == workflow["id"]
    assert result["source"] == "Argo"
    assert result["detection"] is False
    assert result["confidence"] == pytest.approx(0.9)


def test_sara_persists_fencilla_results_and_artifacts(
    armada_with_robot_roster, argo_environment: Argo
):
    armada = armada_with_robot_roster([ROBOT])
    sara, inspections = _run_mission(armada)
    for inspection in inspections:
        record, analysis, run = sara.wait_for_run(
            inspection["inspectionId"], "Succeeded"
        )
        anonymizer, rain, fencilla = _workflows(run)
        assert [w["status"] for w in (anonymizer, rain, fencilla)] == ["Succeeded"] * 3
        _assert_fencilla_result(record, analysis, fencilla)

        assert (
            record["blobStorageLocation"]["storageAccount"] == settings.AZURITE_ACCOUNT
        )
        assert (
            run["id"]
            in json.loads(fencilla["resultJson"])["outputBlobStorageLocation"][
                "blobName"
            ]
        )
        anon, anon_bytes = _artifact(
            armada, anonymizer, analysis["anonymizedSAS"], ANON_ACCOUNT
        )
        _, final_bytes = _artifact(
            armada, fencilla, analysis["visualizedSAS"], VIS_ACCOUNT
        )
        assert (
            anon_bytes
            == _read_blob(armada, record["blobStorageLocation"])
            == final_bytes
            != b""
        )

        workflow = argo_environment.workflow(fencilla["argoWorkflowName"])
        for gate_or_analyzer in (rain, fencilla):
            step_id = gate_or_analyzer["id"].replace("-", "")
            (task,) = [
                t
                for t in workflow["spec"]["templates"][0]["dag"]["tasks"]
                if t["name"].endswith(step_id)
            ]
            args = {p["name"]: p["value"] for p in task["arguments"]["parameters"]}
            assert json.loads(args["inputBlobStorageLocations"]) == [anon]


def test_argo_rain_gate_skips_fencilla(
    armada_with_robot_roster, argo_environment: Argo
):
    argo_environment.set_scenario("rain")
    armada = armada_with_robot_roster([ROBOT])
    sara, inspections = _run_mission(armada)
    for inspection in inspections:
        record, analysis, run = sara.wait_for_run(inspection["inspectionId"], "Skipped")
        anonymizer, rain, fencilla = _workflows(run)
        assert [w["status"] for w in (anonymizer, rain, fencilla)] == [
            "Succeeded",
            "Succeeded",
            "Skipped",
        ]
        assert "rain-drop" in run["skipReason"]
        assert analysis["result"] is None
        assert not any(r["analysisType"] == "Fencilla" for r in record["results"])
        assert _artifact(armada, anonymizer, analysis["anonymizedSAS"], ANON_ACCOUNT)[1]
        workflow = argo_environment.workflow(fencilla["argoWorkflowName"])
        node = workflow["status"]["nodes"][fencilla["argoNodeId"]]
        assert node["phase"] in {"Skipped", "Omitted"}
        assert node["type"] in {"Skipped", "Omitted"}


def test_sara_can_retry_failed_analysis(
    armada_with_robot_roster, argo_environment: Argo
):
    argo_environment.set_scenario("failed")
    armada = armada_with_robot_roster([ROBOT])
    sara, inspections = _run_mission(armada)
    failures = []
    for inspection in inspections:
        inspection_id = inspection["inspectionId"]
        record, analysis, run = sara.wait_for_run(inspection_id, "Failed")
        _, _, fencilla = _workflows(run)
        assert fencilla["status"] == "Failed" and fencilla["errorMessage"]
        assert analysis["result"] is None
        assert not any(r["analysisType"] == "Fencilla" for r in record["results"])
        failures.append((inspection_id, analysis["id"], run, fencilla["id"]))

    argo_environment.set_scenario("dry")
    for _, _, _, workflow_id in failures:
        sara.retry(workflow_id)

    for inspection_id, analysis_id, previous, _ in failures:
        record, analysis, recovered = sara.wait_for_run(
            inspection_id, "Succeeded", after=previous["runNumber"]
        )
        assert analysis["id"] == analysis_id
        assert previous["id"] != recovered["id"]
        assert (
            next(r for r in analysis["runs"] if r["id"] == previous["id"])["status"]
            == "Failed"
        )
        *_, fencilla = _workflows(recovered)
        _assert_fencilla_result(record, analysis, fencilla)
