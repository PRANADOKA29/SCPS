import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config.settings import DATA_LABEL, TARIFF_DISCLAIMER
from src.api import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = PROJECT_ROOT / "data" / "vehicles_sim_30.json"


@pytest.fixture
def client(tmp_path):
    app = create_app(
        db_path=str(tmp_path / "scps-test.db"),
        vehicles_json_path=str(DATASET_PATH),
    )
    with TestClient(app) as test_client:
        yield test_client


def _vehicles_by_category(category: str) -> list[dict[str, str]]:
    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        vehicles = json.load(dataset_file)
    return [vehicle for vehicle in vehicles if vehicle["category"] == category]


def test_root_serves_simulation_ui_with_required_disclaimers(client):
    response = client.get("/")

    assert response.status_code == 200
    assert "DATA SIMULASI" in response.text
    assert TARIFF_DISCLAIMER in response.text
    for element_id in (
        "entry-sivitas-plate",
        "entry-plate",
        "entry-plate-input",
        "ingate-gate-visual",
        "exit-sivitas-plate",
        "exit-plate",
        "exit-identifier",
        "outgate-gate-visual",
    ):
        assert f'id="{element_id}"' in response.text
    assert "Daftar Demo Sivitas Terdaftar (Whitelist)" in response.text
    assert response.text.count("Daftar Demo Kendaraan Non-Sivitas") == 2
    assert "Palang In-Gate" in response.text
    assert "Palang Out-Gate" in response.text


def test_admin_route_serves_operator_console(client):
    response = client.get("/admin")

    assert response.status_code == 200
    assert 'id="whitelist-body"' in response.text
    assert 'id="reset-demo"' in response.text
    assert "DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)" in response.text
    assert "belum memiliki autentikasi produksi" in response.text
    assert "jaringan presentasi tepercaya" in response.text
    assert "operator_id" in response.text
    assert "alasan" in response.text


def test_health_status_and_vehicle_catalog(client):
    health = client.get("/api/health")
    status = client.get("/api/status")
    vehicles = client.get("/api/vehicles")

    assert health.status_code == 200
    assert health.json()["health"] == "ok"
    assert health.json()["data_label"] == DATA_LABEL
    assert health.json()["tariff_disclaimer"] == TARIFF_DISCLAIMER
    assert status.json()["capacity"] == 25
    assert status.json()["offline_pending_count"] == 0
    assert len(vehicles.json()) == 30
    assert all(vehicle["in_park"] is False for vehicle in vehicles.json())


def test_guest_entry_exit_via_qr_api(client):
    guest = _vehicles_by_category("TAMU")[0]
    entry_time = datetime(2026, 1, 1, 8, 0)
    entry = client.post(
        "/api/gate/entry",
        json={
            "plate_number": guest["plate_number"],
            "entry_time": entry_time.isoformat(),
        },
    )

    assert entry.status_code == 201
    entry_body = entry.json()
    assert entry_body["qr_token"].startswith("QR-SIM-")
    assert entry_body["data_label"] == DATA_LABEL

    exit_response = client.post(
        "/api/gate/exit",
        json={
            "identifier": entry_body["qr_token"],
            "exit_time": datetime(2026, 1, 1, 10, 0).isoformat(),
        },
    )

    assert exit_response.status_code == 200
    exit_body = exit_response.json()
    assert exit_body["status"] == "COMPLETED"
    assert exit_body["tariff_amount"] == (
        3000 if guest["vehicle_type"] == "MOTOR" else 7000
    )
    audit_logs = client.get("/api/audit-logs").json()
    entry_log = next(
        log for log in audit_logs if log["event_type"] == "ENTRY_RECORDED"
    )
    exit_log = next(
        log for log in audit_logs if log["event_type"] == "EXIT_RECORDED"
    )
    assert entry_log["detail"]["gate_lane"] == "IN_GATE"
    assert entry_log["detail"]["gate_action"] == "OPEN_VALID_TRANSACTION"
    assert exit_log["detail"]["gate_lane"] == "OUT_GATE"
    assert exit_log["detail"]["gate_action"] == "OPEN_VALID_TRANSACTION"
    assert entry_log["data_label"] == exit_log["data_label"] == DATA_LABEL
    assert client.get("/api/status").json()["available_total"] == 25
    vehicles = client.get("/api/vehicles").json()
    matching = next(v for v in vehicles if v["plate_number"] == guest["plate_number"])
    assert matching["in_park"] is False


def test_duplicate_entry_and_area_full_return_conflicts_and_audit(client):
    sivitas = _vehicles_by_category("SIVITAS")
    guests = _vehicles_by_category("TAMU")
    first_plate = sivitas[0]["plate_number"]
    duplicate_first = client.post(
        "/api/gate/entry", json={"plate_number": first_plate}
    )
    duplicate = client.post(
        "/api/gate/entry", json={"plate_number": first_plate.lower()}
    )
    assert duplicate_first.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "DUPLICATE_ENTRY"

    admissions = [
        client.post("/api/gate/entry", json={"plate_number": vehicle["plate_number"]})
        for vehicle in sivitas[1:15] + guests
    ]
    assert all(response.status_code == 201 for response in admissions)
    assert client.get("/api/status").json()["occupied_total"] == 25

    full = client.post(
        "/api/gate/entry", json={"plate_number": sivitas[15]["plate_number"]}
    )
    assert full.status_code == 409
    assert full.json()["code"] == "AREA_FULL"

    audit_types = [log["event_type"] for log in client.get("/api/audit-logs").json()]
    assert "DUPLICATE_ENTRY" in audit_types
    assert "AREA_FULL" in audit_types


def test_lost_ticket_override_and_reason_validation(client):
    guest = _vehicles_by_category("TAMU")[0]
    entry_time = datetime(2026, 1, 1, 8, 0)
    assert client.post(
        "/api/gate/entry",
        json={
            "plate_number": guest["plate_number"],
            "entry_time": entry_time.isoformat(),
        },
    ).status_code == 201

    short_lost_ticket = client.post(
        "/api/lost-ticket/resolve",
        json={
            "plate_number": guest["plate_number"],
            "operator_id": "ab",
            "reason": "no",
        },
    )
    assert short_lost_ticket.status_code == 422
    assert short_lost_ticket.json()["code"] == "VALIDATION_ERROR"

    lost_ticket = client.post(
        "/api/lost-ticket/resolve",
        json={
            "plate_number": guest["plate_number"],
            "operator_id": "PETUGAS-API",
            "reason": "Tiket simulasi hilang",
            "exit_time": datetime(2026, 1, 1, 9, 0).isoformat(),
        },
    )
    assert lost_ticket.status_code == 200
    assert lost_ticket.json()["status"] == "LOST_TICKET_RESOLVED"
    assert lost_ticket.json()["lost_ticket_penalty"] == 10000

    invalid_override = client.post(
        "/api/gate/override",
        json={
            "action": "OPEN_GATE",
            "operator_id": "PETUGAS-API",
            "reason": "   ",
        },
    )
    assert invalid_override.status_code == 422
    assert invalid_override.json()["code"] == "VALIDATION_ERROR"
    valid_override = client.post(
        "/api/gate/override",
        json={
            "action": "OPEN_GATE",
            "operator_id": "PETUGAS-API",
            "reason": "Pengujian override manual",
        },
    )
    assert valid_override.status_code == 200
    assert valid_override.json()["actor"] == "PETUGAS-API"

    audit = client.get("/api/audit-logs").json()
    audit_types = [log["event_type"] for log in audit]
    assert "LOST_TICKET_RESOLVED" in audit_types
    assert "MANUAL_GATE_OVERRIDE" in audit_types


def test_offline_mode_pending_and_sync_api(client):
    guest = _vehicles_by_category("TAMU")[0]
    enabled = client.post("/api/offline/mode", json={"enabled": True})
    assert enabled.status_code == 200
    assert enabled.json()["offline_mode"] is True

    entry = client.post(
        "/api/gate/entry", json={"plate_number": guest["plate_number"]}
    )
    assert entry.status_code == 201
    status = client.get("/api/status").json()
    assert status["offline_mode"] is True
    assert status["offline_pending_count"] == 1

    blocked_sync = client.post("/api/offline/sync")
    assert blocked_sync.status_code == 409
    assert blocked_sync.json()["code"] == "OFFLINE_MODE_ACTIVE"

    disabled = client.post("/api/offline/mode", json={"enabled": False})
    assert disabled.status_code == 200
    assert disabled.json()["offline_mode"] is False
    assert disabled.json()["synced_count"] == 1
    sync = client.post("/api/offline/sync")
    assert sync.status_code == 200
    assert sync.json()["offline_pending_count"] == 0
    assert client.get("/api/status").json()["offline_pending_count"] == 0
