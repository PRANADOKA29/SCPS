import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config.settings import DATA_LABEL
from src.api import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = PROJECT_ROOT / "data" / "vehicles_sim_30.json"


@pytest.fixture
def client(tmp_path):
    app = create_app(
        db_path=str(tmp_path / "scps-prd-matrix.db"),
        vehicles_json_path=str(DATASET_PATH),
    )
    with TestClient(app) as test_client:
        yield test_client


def _vehicles(category):
    with DATASET_PATH.open(encoding="utf-8") as seed_file:
        return [
            vehicle
            for vehicle in json.load(seed_file)
            if vehicle["category"] == category
        ]


def _audit_types(client):
    return [event["event_type"] for event in client.get("/api/audit-logs").json()]


def _assert_reconciled(client, occupied):
    result = client.get("/api/admin/reconciliation")
    assert result.status_code == 200
    body = result.json()
    assert body["current_occupied"] == occupied
    assert body["active_session_count"] == occupied
    assert body["audit_net_occupied_since_reset"] == occupied
    assert body["session_count_matches"] is True
    assert body["audit_balance_matches"] is True
    assert body["reconciled"] is True
    assert body["data_label"] == DATA_LABEL


def test_tc_01_sivitas_normal_entry_exit_and_zero_amount(client):
    plate = _vehicles("SIVITAS")[0]["plate_number"]
    entry = client.post("/api/gate/entry", json={"plate_number": plate})
    exit_response = client.post("/api/gate/exit", json={"identifier": plate})

    assert entry.status_code == 201
    assert entry.json()["tariff_amount"] == 0
    assert exit_response.status_code == 200
    assert exit_response.json()["tariff_amount"] == 0
    assert {"ENTRY_RECORDED", "EXIT_RECORDED"} <= set(_audit_types(client))
    _assert_reconciled(client, 0)


def test_tc_02_guest_qr_entry_exit(client):
    guest = _vehicles("TAMU")[0]
    entry = client.post(
        "/api/gate/entry", json={"plate_number": guest["plate_number"]}
    )
    exit_response = client.post(
        "/api/gate/exit", json={"identifier": entry.json()["qr_token"]}
    )

    assert entry.status_code == 201
    assert entry.json()["qr_token"].startswith("QR-SIM-")
    assert exit_response.status_code == 200
    assert exit_response.json()["status"] == "COMPLETED"
    assert {"ENTRY_RECORDED", "EXIT_RECORDED"} <= set(_audit_types(client))
    _assert_reconciled(client, 0)


def test_tc_03_duplicate_entry_is_rejected_and_audited(client):
    plate = _vehicles("SIVITAS")[0]["plate_number"]
    assert client.post("/api/gate/entry", json={"plate_number": plate}).status_code == 201
    duplicate = client.post("/api/gate/entry", json={"plate_number": plate})

    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "DUPLICATE_ENTRY"
    assert "DUPLICATE_ENTRY" in _audit_types(client)
    _assert_reconciled(client, 1)


def test_tc_04_full_25_slots_rejects_next_vehicle_and_recovers_slot(client):
    sivitas = _vehicles("SIVITAS")
    guests = _vehicles("TAMU")
    admitted = sivitas[:15] + guests
    entries = [
        client.post("/api/gate/entry", json={"plate_number": vehicle["plate_number"]})
        for vehicle in admitted
    ]
    assert all(response.status_code == 201 for response in entries)
    assert client.get("/api/status").json()["occupied_total"] == 25

    blocked = client.post(
        "/api/gate/entry", json={"plate_number": sivitas[15]["plate_number"]}
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "AREA_FULL"

    exited = client.post(
        "/api/gate/exit",
        json={"identifier": entries[0].json()["plate_number"]},
    )
    retry = client.post(
        "/api/gate/entry", json={"plate_number": sivitas[15]["plate_number"]}
    )
    assert exited.status_code == 200
    assert retry.status_code == 201
    assert retry.json()["occupancy"]["occupied_total"] == 25
    assert "AREA_FULL" in _audit_types(client)
    _assert_reconciled(client, 25)


def test_tc_05_lost_guest_ticket_is_resolved_and_audited(client):
    guest = _vehicles("TAMU")[0]
    assert client.post(
        "/api/gate/entry", json={"plate_number": guest["plate_number"]}
    ).status_code == 201
    result = client.post(
        "/api/lost-ticket/resolve",
        json={
            "plate_number": guest["plate_number"],
            "operator_id": "PETUGAS-01",
            "reason": "Verifikasi tiket simulasi",
        },
    )

    assert result.status_code == 200
    assert result.json()["status"] == "LOST_TICKET_RESOLVED"
    assert "LOST_TICKET_RESOLVED" in _audit_types(client)
    _assert_reconciled(client, 0)


def test_tc_06_offline_entry_exit_and_sync_are_audited(client):
    guest = _vehicles("TAMU")[0]
    assert client.post("/api/offline/mode", json={"enabled": True}).status_code == 200
    entry = client.post(
        "/api/gate/entry", json={"plate_number": guest["plate_number"]}
    )
    exit_response = client.post(
        "/api/gate/exit", json={"identifier": entry.json()["qr_token"]}
    )
    synced = client.post("/api/offline/mode", json={"enabled": False})

    assert entry.status_code == 201
    assert exit_response.status_code == 200
    assert synced.json()["synced_count"] == 2
    assert {"ENTRY_RECORDED", "EXIT_RECORDED", "OFFLINE_BUFFER_SYNCED"} <= set(
        _audit_types(client)
    )
    _assert_reconciled(client, 0)


def test_tc_07_valid_manual_override_is_recorded(client):
    response = client.post(
        "/api/gate/override",
        json={
            "action": "OPEN_GATE",
            "operator_id": "PETUGAS-01",
            "reason": "Keperluan demo valid",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "RECORDED"
    assert "MANUAL_GATE_OVERRIDE" in _audit_types(client)
    _assert_reconciled(client, 0)


def test_neg_01_invalid_plate_returns_400_and_audit(client):
    response = client.post("/api/gate/entry", json={"plate_number": "@@@"})

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_PLATE_FORMAT"
    assert "INVALID_PLATE_REJECTED" in _audit_types(client)
    _assert_reconciled(client, 0)


def test_neg_02_short_operator_or_reason_is_rejected_and_audited(client):
    guest = _vehicles("TAMU")[0]
    override = client.post(
        "/api/gate/override",
        json={"action": "OPEN_GATE", "operator_id": "ab", "reason": "no"},
    )
    lost_ticket = client.post(
        "/api/lost-ticket/resolve",
        json={
            "plate_number": guest["plate_number"],
            "operator_id": "ab",
            "reason": "no",
        },
    )

    assert override.status_code == 422
    assert lost_ticket.status_code == 422
    assert {"MANUAL_OVERRIDE_REJECTED", "LOST_TICKET_REJECTED"} <= set(
        _audit_types(client)
    )
    _assert_reconciled(client, 0)


def test_neg_03_ghost_exit_returns_404_without_underflow(client):
    response = client.post(
        "/api/gate/exit", json={"identifier": "QR-SIM-NOT-ISSUED"}
    )

    assert response.status_code == 404
    assert response.json()["code"] == "SESSION_NOT_FOUND"
    assert "ACTIVE_SESSION_NOT_FOUND" in _audit_types(client)
    _assert_reconciled(client, 0)


def test_neg_04_eleventh_guest_is_rejected_at_ten_slot_quota(client):
    guests = _vehicles("TAMU")
    db_path = client.app.state.db_path
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            """
            INSERT INTO vehicles (
                sim_id, data_label, plate_number, vehicle_type, category, holder_label
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "SIM-TEST-GUEST-011",
                DATA_LABEL,
                "B 1112 KBH",
                "MOTOR",
                "TAMU",
                "Tamu Simulasi Tambahan",
            ),
        )
        connection.commit()
    finally:
        connection.close()

    admitted = [
        client.post("/api/gate/entry", json={"plate_number": guest["plate_number"]})
        for guest in guests
    ]
    rejected = client.post(
        "/api/gate/entry", json={"plate_number": "B 1112 KBH"}
    )

    assert all(response.status_code == 201 for response in admitted)
    assert rejected.status_code == 403
    assert rejected.json()["code"] == "QUOTA_FULL"
    assert client.get("/api/status").json()["tamu_count"] == 10
    assert "AREA_FULL" in _audit_types(client)
    _assert_reconciled(client, 10)


def test_neg_05_lost_ticket_for_sivitas_or_inactive_guest_is_rejected(client):
    sivitas = _vehicles("SIVITAS")[0]["plate_number"]
    guest = _vehicles("TAMU")[0]["plate_number"]
    assert client.post("/api/gate/entry", json={"plate_number": sivitas}).status_code == 201
    active_sivitas = client.post(
        "/api/lost-ticket/resolve",
        json={
            "plate_number": sivitas,
            "operator_id": "PETUGAS-01",
            "reason": "Uji tiket sivitas",
        },
    )
    inactive_guest = client.post(
        "/api/lost-ticket/resolve",
        json={
            "plate_number": guest,
            "operator_id": "PETUGAS-01",
            "reason": "Uji sesi tidak aktif",
        },
    )

    assert active_sivitas.status_code == 409
    assert inactive_guest.status_code == 409
    assert active_sivitas.json()["code"] == "LOST_TICKET_NOT_ELIGIBLE"
    assert inactive_guest.json()["code"] == "LOST_TICKET_NOT_ELIGIBLE"
    assert _audit_types(client).count("LOST_TICKET_REJECTED") == 2
    _assert_reconciled(client, 1)


def test_anpr_01_whitelist_entry_auto_opens_and_audits(client):
    response = client.post(
        "/api/anpr/scan", json={"preset_id": "SIVITAS_WHITELIST_VALID"}
    )
    body = response.json()

    assert response.status_code == 201
    assert body["confidence_score"] >= 85
    assert body["whitelist_verified"] is True
    assert body["bounding_box_status"] == "GREEN_WHITELIST"
    assert body["gate_action"] == "AUTO_OPEN"
    assert "ANPR_AUTO_GATE_OPEN" in _audit_types(client)
    _assert_reconciled(client, 1)


def test_anpr_02_whitelist_exit_closes_active_sivitas_session(client):
    entry = client.post(
        "/api/anpr/scan", json={"preset_id": "SIVITAS_WHITELIST_VALID"}
    )
    exit_response = client.post(
        "/api/anpr/scan", json={"preset_id": "SIVITAS_EXIT"}
    )

    assert entry.status_code == 201
    assert exit_response.status_code == 200
    assert exit_response.json()["gate_action"] == "AUTO_OPEN"
    assert exit_response.json()["transaction"]["tariff_amount"] == 0
    assert "EXIT_RECORDED" in _audit_types(client)
    _assert_reconciled(client, 0)


def test_anpr_03_guest_non_whitelist_stays_closed(client):
    response = client.post(
        "/api/anpr/scan", json={"preset_id": "GUEST_NON_WHITELIST"}
    )

    assert response.status_code == 403
    assert response.json()["code"] == "NON_WHITELIST"
    assert response.json()["bounding_box_status"] == "RED_REJECTED"
    assert response.json()["gate_action"] == "STAY_CLOSED"
    assert "NON_WHITELIST" in _audit_types(client)
    _assert_reconciled(client, 0)


def test_anpr_04_low_confidence_is_yellow_logged_and_stays_closed(client):
    response = client.post(
        "/api/anpr/scan", json={"preset_id": "LOW_CONFIDENCE"}
    )

    assert response.status_code == 200
    assert response.json()["confidence_score"] < 85
    assert response.json()["bounding_box_status"] == "YELLOW_LOW_CONFIDENCE"
    assert response.json()["gate_action"] == "STAY_CLOSED"
    assert "ANPR_LOW_CONFIDENCE" in _audit_types(client)
    _assert_reconciled(client, 0)


def test_reconciliation_and_json_csv_audit_exports_cover_demo_events(client):
    entry = client.post(
        "/api/anpr/scan", json={"preset_id": "SIVITAS_WHITELIST_VALID"}
    )
    client.post("/api/anpr/scan", json={"preset_id": "SIVITAS_EXIT"})
    client.post(
        "/api/gate/override",
        json={
            "action": "OPEN_GATE",
            "operator_id": "PETUGAS-01",
            "reason": "Uji audit ekspor",
        },
    )
    client.post("/api/admin/reset-demo")

    audit_json = client.get("/api/audit-logs")
    audit_csv = client.get("/api/audit-logs/export.csv")
    reconciliation = client.get("/api/admin/reconciliation").json()

    assert entry.status_code == 201
    assert audit_json.status_code == 200
    assert any(log["event_type"] == "ANPR_AUTO_GATE_OPEN" for log in audit_json.json())
    assert all(log["data_label"] == DATA_LABEL for log in audit_json.json())
    assert audit_csv.status_code == 200
    assert audit_csv.headers["content-type"].startswith("text/csv")
    assert "scps-audit-simulasi.csv" in audit_csv.headers["content-disposition"]
    assert "DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI)" in audit_csv.text
    assert "MANUAL_GATE_OVERRIDE" in audit_csv.text
    assert "AUDIT_LOG_RESET" in audit_csv.text
    assert reconciliation["audit_event_counts"]["ANPR_AUTO_GATE_OPEN"] == 2
    assert reconciliation["audit_event_counts"]["MANUAL_GATE_OVERRIDE"] == 1
    assert reconciliation["audit_event_counts"]["AUDIT_LOG_RESET"] == 1
    assert reconciliation["reconciled"] is True
    _assert_reconciled(client, 0)
