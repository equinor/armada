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


def assert_fencilla_results_and_artifacts(
    armada: Armada, argo: Argo, sara: SaraInspectionApi, inspection_ids: list[str]
) -> None:
    for inspection_id in inspection_ids:
        record, analysis, run = sara.wait_for_fencilla_success(inspection_id)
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

        workflow = argo.workflow(fencilla["argoWorkflowName"])
        for gate_or_analyzer in (rain, fencilla):
            step_id = gate_or_analyzer["id"].replace("-", "")
            (task,) = [
                t
                for t in workflow["spec"]["templates"][0]["dag"]["tasks"]
                if t["name"].endswith(step_id)
            ]
            args = {p["name"]: p["value"] for p in task["arguments"]["parameters"]}
            assert json.loads(args["inputBlobStorageLocations"]) == [anon]
