import json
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
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.sara_backend_api import SaraInspectionApi


def _dag_tasks(workflow: dict) -> list[dict]:
    spec = workflow["spec"]
    (entrypoint,) = [t for t in spec["templates"] if t["name"] == spec["entrypoint"]]
    return entrypoint["dag"]["tasks"]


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


def assert_analysis_results_and_artifacts(
    armada: Armada,
    argo: Argo,
    sara: SaraInspectionApi,
    inspection_id: str,
    analysis_type: str,
) -> None:
    record, analysis, run = sara.wait_for_analysis_success(inspection_id, analysis_type)
    steps = sorted(run["workflows"], key=lambda w: w["stepNumber"])
    expected_steps = {
        "Anonymize": ["anonymizer"],
        "Fencilla": ["anonymizer", "rain-drop", "fencilla"],
    }
    assert [w["workflowType"] for w in steps] == expected_steps[analysis_type]
    for step in steps:
        assert step["status"] == "Succeeded", step["id"]

    assert record["blobStorageLocation"]["storageAccount"] == settings.AZURITE_ACCOUNT
    anon, anon_bytes = _artifact(
        armada, steps[0], analysis["anonymizedSAS"], ANON_ACCOUNT
    )
    assert anon_bytes == _read_blob(armada, record["blobStorageLocation"]) != b""
    if analysis_type == "Anonymize":
        return

    _, rain, fencilla = steps
    _assert_fencilla_result(record, analysis, fencilla)
    final, final_bytes = _artifact(
        armada, fencilla, analysis["visualizedSAS"], VIS_ACCOUNT
    )
    assert run["id"] in final["blobName"]
    assert final_bytes == anon_bytes

    tasks = _dag_tasks(argo.workflow(fencilla["argoWorkflowName"]))
    for gate_or_analyzer in (rain, fencilla):
        step_id = gate_or_analyzer["id"].replace("-", "")
        (task,) = [t for t in tasks if t["name"].endswith(step_id)]
        args = {p["name"]: p["value"] for p in task["arguments"]["parameters"]}
        assert json.loads(args["inputBlobStorageLocations"]) == [anon]
