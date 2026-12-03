import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from config.settings import DATA_LABEL, TARIFF_DISCLAIMER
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


def _plate_for(category: str, index: int = 0) -> str:
    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        vehicles = json.load(dataset_file)
    matching_plates = [
        vehicle["plate_number"]
        for vehicle in vehicles
        if vehicle["category"] == category
    ]
    return matching_plates[index]


def test_tc01_sivitas_entry_exit_is_free_and_restores_capacity(parking_system):
    db_path, engine = parking_system
    entry_time = datetime(2026, 1, 1, 8, 0)
    entry = engine.process_entry(_plate_for("SIVITAS"), entry_time)

    assert entry["status"] == "ACCEPTED"
    assert entry["qr_token"] is None
    assert entry["occupancy"]["occupied_total"] == 1
    assert entry["occupancy"]["available_total"] == 24

    result = engine.process_exit(entry["plate_number"], entry_time + timedelta(hours=5))

    assert result["status"] == "COMPLETED"
    assert result["tariff_amount"] == 0
    assert result["session_status"] == "COMPLETED"
    assert result["occupancy"]["occupied_total"] == 0
    assert result["occupancy"]["available_total"] == 25
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT status, tariff_amount FROM parking_sessions"
        ).fetchone() == ("COMPLETED", 0)


def test_tc02_guest_qr_exit_calculates_simulated_tariff(parking_system):
    db_path, engine = parking_system
    entry_time = datetime(2026, 1, 1, 8, 0)
    entry = engine.process_entry(_plate_for("TAMU"), entry_time)

    assert entry["status"] == "ACCEPTED"
    assert entry["qr_token"].startswith("QR-SIM-")
    assert entry["occupancy"]["available_total"] == 24

    result = engine.process_exit(entry["qr_token"], entry_time + timedelta(hours=2))

    assert result["status"] == "COMPLETED"
    assert result["billed_hours"] == 2
    assert result["duration_minutes"] == 120
    expected_tariff = 3000 if entry["vehicle_type"] == "MOTOR" else 7000
    assert result["tariff_amount"] == expected_tariff
    assert result["tariff_disclaimer"] == TARIFF_DISCLAIMER
    assert result["data_label"] == DATA_LABEL
    assert result["occupancy"]["available_total"] == 25
    with sqlite3.connect(db_path) as connection:
        assert connection.execute(
            "SELECT status, tariff_amount FROM parking_sessions"
        ).fetchone() == ("COMPLETED", expected_tariff)


@pytest.mark.parametrize(
    ("vehicle_type", "first_hour", "next_hour", "expected"),
    [
        ("MOTOR", 2000, 1000, 3000),
        ("MOBIL", 5000, 2000, 7000),
    ],
)
def test_guest_tariff_rounds_any_positive_fraction_up(
    parking_system, vehicle_type, first_hour, next_hour, expected
):
    _, engine = parking_system
    result = engine.calculate_simulated_tariff(
        "TAMU",
        vehicle_type,
        datetime(2026, 1, 1, 8, 0),
        datetime(2026, 1, 1, 9, 1),
    )

    assert first_hour + next_hour == expected
    assert result["billed_hours"] == 2
    assert result["tariff_amount"] == expected


def test_sivitas_tariff_is_zero_independent_of_duration(parking_system):
    _, engine = parking_system
    result = engine.calculate_simulated_tariff(
        "SIVITAS",
        "MOBIL",
        datetime(2026, 1, 1, 8, 0),
        datetime(2026, 1, 2, 8, 0),
    )

    assert result["billed_hours"] == 24
    assert result["tariff_amount"] == 0


def test_tc03_duplicate_entry_is_rejected_without_changing_occupancy(parking_system):
    _, engine = parking_system
    plate = _plate_for("SIVITAS")
    entry_time = datetime(2026, 1, 1, 8, 0)
    first_entry = engine.process_entry(plate, entry_time)

    duplicate = engine.process_entry(f"  {plate.lower()}  ", entry_time)

    assert first_entry["status"] == "ACCEPTED"
    assert duplicate["status"] == "REJECTED"
    assert duplicate["code"] == "DUPLICATE_ENTRY"
    assert engine.get_occupancy_summary()["occupied_total"] == 1


def test_tc04_area_full_rejects_26th_and_allows_entry_after_exit(parking_system):
    _, engine = parking_system
    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        vehicles = json.load(dataset_file)
    sivitas = [vehicle for vehicle in vehicles if vehicle["category"] == "SIVITAS"]
    guests = [vehicle for vehicle in vehicles if vehicle["category"] == "TAMU"]
    admitted_plates = [
        vehicle["plate_number"] for vehicle in sivitas[:15] + guests
    ]
    next_plate = sivitas[15]["plate_number"]
    entry_time = datetime(2026, 1, 1, 8, 0)
    entered = [
        engine.process_entry(plate, entry_time) for plate in admitted_plates
    ]

    assert all(result["status"] == "ACCEPTED" for result in entered)
    assert engine.get_occupancy_summary()["occupied_total"] == 25
    rejected = engine.process_entry(next_plate, entry_time)

    assert rejected["status"] == "REJECTED"
    assert rejected["code"] == "AREA_FULL"

    engine.process_exit(entered[0]["plate_number"], entry_time + timedelta(hours=1))
    retry = engine.process_entry(next_plate, entry_time + timedelta(hours=1))

    assert retry["status"] == "ACCEPTED"
    assert retry["occupancy"]["occupied_total"] == 25


def test_unknown_vehicle_and_missing_active_session_are_rejected(parking_system):
    _, engine = parking_system

    unknown = engine.process_entry("UNKNOWN SIM")
    missing_exit = engine.process_exit("QR-SIM-NOT-ISSUED")

    assert unknown["status"] == "REJECTED"
    assert unknown["code"] == "UNKNOWN_VEHICLE"
    assert missing_exit["status"] == "REJECTED"
    assert missing_exit["code"] == "SESSION_NOT_FOUND"


def test_occupancy_summary_matches_active_session_count(parking_system):
    db_path, engine = parking_system
    plates = [_plate_for("SIVITAS"), _plate_for("TAMU")]
    entry_time = datetime(2026, 1, 1, 8, 0)
    for plate in plates:
        engine.process_entry(plate, entry_time)

    summary = engine.get_occupancy_summary()
    with sqlite3.connect(db_path) as connection:
        active_count = connection.execute(
            "SELECT COUNT(*) FROM parking_sessions WHERE status = 'IN_PARK'"
        ).fetchone()[0]

    assert summary["occupied_total"] == active_count == 2
    assert summary["sivitas_count"] == 1
    assert summary["tamu_count"] == 1
    assert summary["available_total"] == 23
    assert summary["data_label"] == DATA_LABEL


def test_category_quota_preserves_sivitas_allocation(parking_system):
    db_path, _ = parking_system
    engine = ParkingEngine(
        db_path,
        {"SIVITAS_QUOTA_LIMIT": 15, "GENERAL_QUOTA_LIMIT": 5},
    )
    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        vehicles = json.load(dataset_file)
    guests = [vehicle for vehicle in vehicles if vehicle["category"] == "TAMU"]
    sivitas = [vehicle for vehicle in vehicles if vehicle["category"] == "SIVITAS"]
    entry_time = datetime(2026, 1, 1, 8, 0)

    guest_entries = [
        engine.process_entry(vehicle["plate_number"], entry_time)
        for vehicle in guests[:5]
    ]
    assert all(result["status"] == "ACCEPTED" for result in guest_entries)
    guest_quota_rejection = engine.process_entry(guests[5]["plate_number"], entry_time)
    assert guest_quota_rejection["status"] == "REJECTED"
    assert guest_quota_rejection["reason"] == "CATEGORY_QUOTA_REACHED"
    for vehicle in sivitas[:15]:
        assert engine.process_entry(vehicle["plate_number"], entry_time)["status"] == (
            "ACCEPTED"
        )

    sivitas_quota_rejection = engine.process_entry(
        sivitas[15]["plate_number"], entry_time
    )
    assert sivitas_quota_rejection["status"] == "REJECTED"
    assert sivitas_quota_rejection["reason"] == "CATEGORY_QUOTA_REACHED"
    assert engine.get_occupancy_summary()["occupied_total"] == 20
