import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from config.settings import DATA_LABEL, LOST_TICKET_PENALTY
from src.audit_offline import (
    enqueue_offline_event,
    get_pending_offline_events,
    record_audit_event,
    sync_offline_buffer,
)
from src.db import DatabaseManager
from src.parking_engine import ParkingEngine


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = PROJECT_ROOT / "data" / "vehicles_sim_30.json"


@pytest.fixture
def parking_system(tmp_path):
    db_path = str(tmp_path / "scps.db")
    DatabaseManager.init_db(db_path)
    DatabaseManager.seed_vehicles_from_json(db_path, str(DATASET_PATH))
    return db_path, ParkingEngine(db_path)


def _vehicles_by_category(category: str) -> list[dict[str, str]]:
    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        vehicles = json.load(dataset_file)
    return [vehicle for vehicle in vehicles if vehicle["category"] == category]


def test_tc05_lost_guest_ticket_applies_penalty_and_restores_slot(parking_system):
    db_path, engine = parking_system
    guest = _vehicles_by_category("TAMU")[0]
    entry_time = datetime(2026, 1, 1, 8, 0)
    entry = engine.process_entry(guest["plate_number"], entry_time)

    result = engine.resolve_lost_ticket(
        guest["plate_number"],
        operator_id="PETUGAS-01",
        reason="Tiket tidak dapat ditunjukkan",
        exit_time=entry_time + timedelta(hours=2),
    )

    expected_base = 3000 if guest["vehicle_type"] == "MOTOR" else 7000
    assert entry["status"] == "ACCEPTED"
    assert result["status"] == "LOST_TICKET_RESOLVED"
    assert result["base_tariff_amount"] == expected_base
    assert result["lost_ticket_penalty"] == LOST_TICKET_PENALTY
    assert result["tariff_amount"] == expected_base + LOST_TICKET_PENALTY
    assert result["data_label"] == DATA_LABEL
    assert result["occupancy"]["occupied_total"] == 0
    with sqlite3.connect(db_path) as connection:
        session = connection.execute(
            "SELECT status, tariff_amount FROM parking_sessions"
        ).fetchone()
        audit = connection.execute(
            """
            SELECT event_type, actor, plate_number, reason, data_label
            FROM audit_logs
            WHERE event_type = 'LOST_TICKET_RESOLVED'
            """
        ).fetchone()
    assert session == (
        "LOST_TICKET_RESOLVED",
        expected_base + LOST_TICKET_PENALTY,
    )
    assert audit == (
        "LOST_TICKET_RESOLVED",
        "PETUGAS-01",
        guest["plate_number"],
        "Tiket tidak dapat ditunjukkan",
        DATA_LABEL,
    )


def test_tc07_manual_override_requires_reason_and_audits_operator(parking_system):
    db_path, engine = parking_system
    action_time = datetime(2026, 1, 1, 9, 15)

    with pytest.raises(ValueError, match="reason"):
        engine.trigger_manual_override("OPEN_GATE", "PETUGAS-02", "  ")

    result = engine.trigger_manual_override(
        "OPEN_GATE",
        "PETUGAS-02",
        "Kendaraan ambulans simulasi",
        plate_number=" dk 1001 pb ",
        timestamp=action_time,
    )

    assert result["status"] == "RECORDED"
    assert result["action"] == "OPEN_GATE"
    assert result["timestamp"] == action_time.isoformat()
    with sqlite3.connect(db_path) as connection:
        audit = connection.execute(
            """
            SELECT timestamp, event_type, actor, plate_number, reason, data_label
            FROM audit_logs
            WHERE event_type = 'MANUAL_GATE_OVERRIDE'
            """
        ).fetchone()
    assert audit == (
        action_time.isoformat(),
        "MANUAL_GATE_OVERRIDE",
        "PETUGAS-02",
        "DK1001PB",
        "Kendaraan ambulans simulasi",
        DATA_LABEL,
    )


def test_audit_logs_are_append_only_and_rejections_are_audited(parking_system):
    db_path, engine = parking_system
    plate = _vehicles_by_category("SIVITAS")[0]["plate_number"]
    entry_time = datetime(2026, 1, 1, 8, 0)
    engine.process_entry(plate, entry_time)
    duplicate = engine.process_entry(plate, entry_time)
    assert duplicate["code"] == "DUPLICATE_ENTRY"

    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        all_vehicles = json.load(dataset_file)
    sivitas = [v for v in all_vehicles if v["category"] == "SIVITAS"]
    guests = [v for v in all_vehicles if v["category"] == "TAMU"]
    other_engine = ParkingEngine(db_path)
    remaining = [
        other_engine.process_entry(v["plate_number"], entry_time)
        for v in sivitas[1:15] + guests
    ]
    assert all(result["status"] == "ACCEPTED" for result in remaining)
    full_rejection = other_engine.process_entry(sivitas[15]["plate_number"], entry_time)
    assert full_rejection["code"] == "AREA_FULL"

    with sqlite3.connect(db_path) as connection:
        events = {
            row[0]: row[1]
            for row in connection.execute(
                """
                SELECT event_type, COUNT(*)
                FROM audit_logs
                GROUP BY event_type
                """
            )
        }
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE audit_logs SET reason = 'tampered' WHERE event_type = 'ENTRY_RECORDED'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM audit_logs WHERE event_type = 'ENTRY_RECORDED'"
            )

    assert events["DUPLICATE_ENTRY"] == 1
    assert events["AREA_FULL"] == 1
    assert engine.get_occupancy_summary()["occupied_total"] == 25


def test_tc06_offline_events_are_buffered_then_synced(parking_system):
    db_path, engine = parking_system
    guest = _vehicles_by_category("TAMU")[0]
    entry_time = datetime(2026, 1, 1, 8, 0)
    assert engine.set_offline_mode(True) == 0

    entry = engine.process_entry(guest["plate_number"], entry_time)
    exit_result = engine.process_exit(
        entry["qr_token"], entry_time + timedelta(hours=1)
    )
    pending = get_pending_offline_events(db_path)

    assert entry["status"] == "ACCEPTED"
    assert exit_result["status"] == "COMPLETED"
    assert [event["event_type"] for event in pending] == [
        "ENTRY_RECORDED",
        "EXIT_RECORDED",
    ]
    assert all(event["payload"]["data_label"] == DATA_LABEL for event in pending)
    assert engine.set_offline_mode(False) == 2
    assert engine.offline_mode is False
    assert get_pending_offline_events(db_path) == []
    assert sync_offline_buffer(db_path) == 0

    with sqlite3.connect(db_path) as connection:
        buffered_statuses = connection.execute(
            "SELECT DISTINCT status FROM offline_buffer"
        ).fetchall()
        session_synced = connection.execute(
            "SELECT is_offline_synced FROM parking_sessions"
        ).fetchone()[0]
        audit_events = {
            row[0]
            for row in connection.execute(
                "SELECT event_type FROM audit_logs"
            ).fetchall()
        }
    assert buffered_statuses == [("SYNCED",)]
    assert session_synced == 1
    assert {
        "ENTRY_RECORDED",
        "EXIT_RECORDED",
        "OFFLINE_BUFFER_SYNCED",
    } <= audit_events


def test_standalone_audit_and_offline_buffer_helpers(parking_system):
    db_path, _ = parking_system
    occurred_at = datetime(2026, 1, 1, 10, 0)

    audit_id = record_audit_event(
        db_path,
        "OPERATOR_NOTE",
        actor="PETUGAS-03",
        reason=None,
        detail={"note": "Simulasi"},
        timestamp=occurred_at,
    )
    event_id = enqueue_offline_event(
        db_path,
        "HEARTBEAT",
        {"source": "gate-simulator"},
        created_at=occurred_at,
    )

    pending = get_pending_offline_events(db_path)
    assert pending[0]["id"] == event_id
    assert pending[0]["payload"]["source"] == "gate-simulator"
    assert sync_offline_buffer(db_path) == 1
    with sqlite3.connect(db_path) as connection:
        audit = connection.execute(
            "SELECT actor, timestamp, data_label FROM audit_logs WHERE id = ?",
            (audit_id,),
        ).fetchone()
    assert audit == ("PETUGAS-03", occurred_at.isoformat(), DATA_LABEL)
