import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from config.settings import DATA_LABEL
from src.api import create_app
from src.plates import normalize_plate


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = PROJECT_ROOT / "data" / "vehicles_sim_30.json"


def _client(tmp_path):
    app = create_app(
        db_path=str(tmp_path / "scps-anpr-test.db"),
        vehicles_json_path=str(DATASET_PATH),
    )
    return TestClient(app)


def test_plate_normalization_removes_all_whitespace_and_uppercases():
    assert normalize_plate(" dk \t1001\npb ") == "DK1001PB"


def test_sivitas_scan_opens_virtual_gate_and_duplicate_is_rejected(tmp_path):
    with _client(tmp_path) as client:
        entry = client.post(
            "/api/anpr/scan", json={"preset_id": "SIVITAS_WHITELIST_VALID"}
        )
        duplicate = client.post(
            "/api/anpr/scan", json={"preset_id": "SIVITAS_WHITELIST_VALID"}
        )

        assert entry.status_code == 201
        assert entry.json()["plate_detected"] == "DK 1001 PB"
        assert entry.json()["bounding_box_status"] == "GREEN_WHITELIST"
        assert entry.json()["whitelist_verified"] is True
        assert entry.json()["gate_action"] == "AUTO_OPEN"
        assert entry.json()["data_label"] == DATA_LABEL
        assert entry.json()["transaction"]["tariff_amount"] == 0
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "DUPLICATE_ENTRY"
        assert duplicate.json()["gate_action"] == "STAY_CLOSED"
        audit_logs = client.get("/api/audit-logs").json()
        event_types = {entry["event_type"] for entry in audit_logs}
        assert {"ENTRY_RECORDED", "ANPR_AUTO_GATE_OPEN", "DUPLICATE_ENTRY"} <= (
            event_types
        )
        entry_log = next(
            log for log in audit_logs if log["event_type"] == "ENTRY_RECORDED"
        )
        auto_open_log = next(
            log for log in audit_logs if log["event_type"] == "ANPR_AUTO_GATE_OPEN"
        )
        duplicate_log = next(
            log for log in audit_logs if log["event_type"] == "DUPLICATE_ENTRY"
        )
        assert entry_log["detail"]["gate_lane"] == "IN_GATE"
        assert entry_log["detail"]["gate_action"] == "AUTO_OPEN"
        assert auto_open_log["detail"]["gate_action"] == "AUTO_OPEN"
        assert duplicate_log["detail"]["gate_action"] == "STAY_CLOSED"
        assert all(log["data_label"] == DATA_LABEL for log in audit_logs)


def test_non_whitelist_and_low_confidence_are_rejected_and_audited(tmp_path):
    with _client(tmp_path) as client:
        guest = client.post(
            "/api/anpr/scan", json={"preset_id": "GUEST_NON_WHITELIST"}
        )
        blurry = client.post(
            "/api/anpr/scan", json={"preset_id": "LOW_CONFIDENCE"}
        )

        assert guest.status_code == 403
        assert guest.json()["code"] == "NON_WHITELIST"
        assert guest.json()["bounding_box_status"] == "RED_REJECTED"
        assert guest.json()["whitelist_verified"] is False
        assert guest.json()["gate_action"] == "STAY_CLOSED"
        assert blurry.status_code == 200
        assert blurry.json()["confidence_score"] < 85
        assert blurry.json()["bounding_box_status"] == "YELLOW_LOW_CONFIDENCE"
        assert blurry.json()["code"] == "LOW_CONFIDENCE"
        audit_logs = client.get("/api/audit-logs").json()
        audit_types = {entry["event_type"] for entry in audit_logs}
        assert {"NON_WHITELIST", "ANPR_LOW_CONFIDENCE"} <= audit_types
        rejection_logs = [
            log
            for log in audit_logs
            if log["event_type"] in {"NON_WHITELIST", "ANPR_LOW_CONFIDENCE"}
        ]
        assert all(log["detail"]["gate_lane"] == "IN_GATE" for log in rejection_logs)
        assert all(
            log["detail"]["gate_action"] == "STAY_CLOSED"
            and log["data_label"] == DATA_LABEL
            for log in rejection_logs
        )


def test_whitespace_normalized_entry_and_sivitas_exit_are_free(tmp_path):
    with _client(tmp_path) as client:
        entry = client.post(
            "/api/anpr/scan",
            json={
                "preset_id": "SIVITAS_WHITELIST_VALID",
                "plate_number": " dk \t1001\npb ",
            },
        )
        exit_response = client.post(
            "/api/anpr/scan", json={"preset_id": "SIVITAS_EXIT"}
        )

        assert entry.status_code == 201
        assert exit_response.status_code == 200
        assert exit_response.json()["code"] == "EXIT_RECORDED"
        assert exit_response.json()["gate_action"] == "AUTO_OPEN"
        assert exit_response.json()["transaction"]["tariff_amount"] == 0
        audit_logs = client.get("/api/audit-logs").json()
        exit_log = next(
            log for log in audit_logs if log["event_type"] == "EXIT_RECORDED"
        )
        assert exit_log["detail"]["gate_lane"] == "OUT_GATE"
        assert exit_log["detail"]["gate_action"] == "AUTO_OPEN"
        assert client.get("/api/status").json()["occupied_total"] == 0


def test_ghost_exit_invalid_plate_and_override_minimums(tmp_path):
    with _client(tmp_path) as client:
        ghost_exit = client.post(
            "/api/anpr/scan", json={"preset_id": "SIVITAS_EXIT"}
        )
        invalid_plate = client.post(
            "/api/anpr/scan",
            json={
                "preset_id": "SIVITAS_WHITELIST_VALID",
                "plate_number": "INVALID",
            },
        )
        invalid_override = client.post(
            "/api/gate/override",
            json={"action": "OPEN_GATE", "operator_id": "ab", "reason": "no"},
        )

        assert ghost_exit.status_code == 404
        assert ghost_exit.json()["code"] == "SESSION_NOT_FOUND"
        assert invalid_plate.status_code == 400
        assert invalid_plate.json()["code"] == "INVALID_PLATE_FORMAT"
        assert invalid_override.status_code == 422
        audit_logs = client.get("/api/audit-logs").json()
        ghost_log = next(
            log
            for log in audit_logs
            if log["event_type"] == "ACTIVE_SESSION_NOT_FOUND"
        )
        invalid_log = next(
            log
            for log in audit_logs
            if log["event_type"] == "INVALID_PLATE_REJECTED"
        )
        assert ghost_log["detail"]["gate_lane"] == "OUT_GATE"
        assert ghost_log["detail"]["gate_action"] == "STAY_CLOSED"
        assert invalid_log["detail"]["gate_lane"] == "IN_GATE"
        assert invalid_log["detail"]["gate_action"] == "STAY_CLOSED"
        assert any(
            event["event_type"] == "MANUAL_OVERRIDE_REJECTED"
            for event in audit_logs
        )
        assert all(event["data_label"] == DATA_LABEL for event in audit_logs)


def test_guest_quota_full_returns_forbidden(tmp_path):
    with _client(tmp_path) as client:
        client.app.state.parking_engine.general_quota_limit = 1
        with DATASET_PATH.open(encoding="utf-8") as seed_file:
            guests = [
                item["plate_number"]
                for item in json.load(seed_file)
                if item["category"] == "TAMU"
            ]
        first_guest = client.post(
            "/api/gate/entry", json={"plate_number": guests[0]}
        )
        second_guest = client.post(
            "/api/gate/entry", json={"plate_number": guests[1]}
        )

        assert first_guest.status_code == 201
        assert second_guest.status_code == 403
        assert second_guest.json()["code"] == "QUOTA_FULL"


def test_sivitas_quota_and_demo_reset_preserve_audit_marker(tmp_path):
    with _client(tmp_path) as client:
        with DATASET_PATH.open(encoding="utf-8") as seed_file:
            sivitas = [
                item["plate_number"]
                for item in json.load(seed_file)
                if item["category"] == "SIVITAS"
            ]
        admissions = [
            client.post(
                "/api/anpr/scan",
                json={
                    "preset_id": "SIVITAS_WHITELIST_VALID",
                    "plate_number": plate,
                },
            )
            for plate in sivitas[:15]
        ]
        quota_full = client.post(
            "/api/anpr/scan",
            json={
                "preset_id": "SIVITAS_WHITELIST_VALID",
                "plate_number": sivitas[15],
            },
        )
        assert all(response.status_code == 201 for response in admissions)
        assert quota_full.status_code == 403
        assert quota_full.json()["code"] == "QUOTA_FULL"

        reset = client.post("/api/admin/reset-demo")

        assert reset.status_code == 200
        assert reset.json()["occupancy"]["occupied_total"] == 0
        audit = client.get("/api/audit-logs").json()
        assert audit[0]["event_type"] == "AUDIT_LOG_RESET"
        assert all(event["data_label"] == DATA_LABEL for event in audit)
        with sqlite3.connect(client.app.state.db_path) as connection:
            assert connection.execute(
                "SELECT COUNT(*) FROM parking_sessions"
            ).fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0] == 30
