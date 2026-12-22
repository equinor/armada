from pathlib import Path
from unittest.mock import Mock

import pytest

from robotics_integration_tests.custom_containers.keycloak import Keycloak
from robotics_integration_tests.custom_containers.sara import create_sara_container
from robotics_integration_tests.settings.settings import settings
from robotics_integration_tests.utilities.mqtt_credentials import MqttCredentials
from robotics_integration_tests.utilities.sara_analysis_assertions import _dag_tasks
from robotics_integration_tests.utilities.sara_backend_api import SaraInspectionApi


@pytest.mark.parametrize("account", [settings.AZURITE_ACCOUNT, "customtestaccount"])
def test_all_storage_accounts_use_configured_azurite_account(monkeypatch, account):
    monkeypatch.setattr(settings, "AZURITE_ACCOUNT", account)
    connection_string = (
        f"AccountName={account};BlobEndpoint=http://sara-raw:10000/{account};"
    )
    container = create_sara_container(
        network=Mock(),
        keycloak=Keycloak(container=Mock(), port=8080, alias="keycloak"),
        ca_certificate_file=Path("ca.pem"),
        database_connection_string="local-database",
        raw_storage_connection_string=connection_string,
        mqtt_credentials=MqttCredentials("", "", "", {"sara": "test-password"}),
    )

    assert container.env["Storage__RawStorageAccount"] == account
    assert container.env["Storage__AnonStorageAccount"] == account
    assert container.env["Storage__VisStorageAccount"] == account
    assert (
        container.env[f"BlobStorage__{account}__ConnectionString"] == connection_string
    )
    assert container.env["Authentication__Provider"] == "Oidc"
    assert container.env["KeyVault__UseKeyVault"] == "false"
    assert container.logging_thread is None


@pytest.fixture
def inspection_api(monkeypatch):
    api = SaraInspectionApi("http://sara")
    monkeypatch.setattr(api, "_get", Mock())
    monkeypatch.setattr(
        "robotics_integration_tests.utilities.sara_backend_api.time.sleep", Mock()
    )
    return api


def test_analysis_can_appear_after_inspection(inspection_api):
    run = {"id": "run", "runNumber": 1, "status": "Succeeded"}
    analysis = {"analysisType": "Anonymize", "runs": [run]}
    record = {"analyses": [analysis]}
    inspection_api._get.return_value.json.side_effect = [{"analyses": []}, record]

    assert inspection_api.wait_for_analysis_success("task", "Anonymize") == (
        record,
        analysis,
        run,
    )


@pytest.mark.parametrize("types", [["Anonymize"], ["Fencilla", "Fencilla"]])
def test_rejects_wrong_or_duplicate_analysis(inspection_api, types):
    inspection_api._get.return_value.json.return_value = {
        "analyses": [{"analysisType": name} for name in types]
    }
    with pytest.raises(AssertionError, match="task expected Fencilla"):
        inspection_api.wait_for_analysis_success("task", "Fencilla")


@pytest.mark.parametrize("status", ["Failed", "Skipped"])
def test_terminal_run_fails_without_waiting(inspection_api, status):
    run = {"id": "run", "runNumber": 1, "status": status, "workflows": []}
    inspection_api._get.return_value.json.return_value = {
        "analyses": [{"analysisType": "Fencilla", "runs": [run]}]
    }
    with pytest.raises(AssertionError, match=f"task reached {status}"):
        inspection_api.wait_for_analysis_success("task", "Fencilla")


def test_late_inspection_on_failed_mission_is_rejected(inspection_api):
    late = {
        "installationCode": "HUA",
        "flotillaMissionId": "failed",
        "inspectionId": "task",
        "tag": "tag",
    }
    inspection_api._get.return_value.json.side_effect = [
        {"items": [], "totalPages": 0},
        {"items": [late], "totalPages": 1},
    ]
    with pytest.raises(AssertionError, match="Unexpected or duplicate"):
        inspection_api.wait_for_mission_records("HUA", {"failed": {}})


def test_dag_uses_named_entrypoint_not_first_template():
    spec = {
        "entrypoint": "main",
        "templates": [
            {"name": "other", "dag": {"tasks": []}},
            {"name": "main", "dag": {"tasks": [{"name": "rain"}]}},
        ],
    }
    assert _dag_tasks({"spec": spec}) == [{"name": "rain"}]
