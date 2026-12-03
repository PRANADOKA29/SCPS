import json
import sqlite3
from pathlib import Path

from config.settings import (
    CAR_FIRST_HOUR_FEE,
    CAR_NEXT_HOUR_FEE,
    DATA_LABEL,
    DEFAULT_PARKING_CAPACITY,
    GENERAL_QUOTA_LIMIT,
    GUEST_QUOTA_ALLOCATION,
    LOST_TICKET_PENALTY,
    MOBIL_FIRST_HOUR_FEE,
    MOBIL_NEXT_HOUR_FEE,
    MOTOR_FIRST_HOUR_FEE,
    MOTOR_NEXT_HOUR_FEE,
    SIVITAS_QUOTA_ALLOCATION,
    SIVITAS_QUOTA_LIMIT,
    TARIFF_DISCLAIMER,
)
from src.db import DatabaseManager


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = PROJECT_ROOT / "data" / "vehicles_sim_30.json"
EXPECTED_TABLES = {
    "vehicles",
    "sivitas_whitelist",
    "parking_areas",
    "parking_sessions",
    "offline_buffer",
    "audit_logs",
}


def test_configuration_matches_stage1_simulation_values():
    assert TARIFF_DISCLAIMER == (
        "DATA SIMULASI (NON-OPERASIONAL POLTRADA BALI) — "
        "Bukan tarif resmi Poltrada Bali (Simulasi Akademik)"
    )
    assert DEFAULT_PARKING_CAPACITY == 25
    assert SIVITAS_QUOTA_LIMIT == 15
    assert GENERAL_QUOTA_LIMIT == 10
    assert SIVITAS_QUOTA_ALLOCATION + GUEST_QUOTA_ALLOCATION == 25
    assert SIVITAS_QUOTA_ALLOCATION > GUEST_QUOTA_ALLOCATION
    assert (MOTOR_FIRST_HOUR_FEE, MOTOR_NEXT_HOUR_FEE) == (2000, 1000)
    assert (MOBIL_FIRST_HOUR_FEE, MOBIL_NEXT_HOUR_FEE) == (5000, 2000)
    assert (CAR_FIRST_HOUR_FEE, CAR_NEXT_HOUR_FEE) == (5000, 2000)
    assert LOST_TICKET_PENALTY == 10000


def test_vehicle_dataset_contains_30_simulated_records():
    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        vehicles = json.load(dataset_file)

    assert len(vehicles) == 30
    assert all(vehicle["data_label"] == DATA_LABEL for vehicle in vehicles)
    expected_fields = {
        "sim_id",
        "data_label",
        "plate_number",
        "vehicle_type",
        "category",
        "holder_label",
    }
    assert all(set(vehicle) == expected_fields for vehicle in vehicles)


def test_init_db_creates_required_tables(tmp_path):
    db_path = str(tmp_path / "scps.db")

    DatabaseManager.init_db(db_path)

    with sqlite3.connect(db_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert EXPECTED_TABLES <= tables

    with sqlite3.connect(db_path) as connection:
        expected_columns = {
            "vehicles": {
                "sim_id",
                "data_label",
                "plate_number",
                "vehicle_type",
                "category",
                "holder_label",
            },
            "sivitas_whitelist": {"sim_id", "data_label"},
            "parking_areas": {
                "area_id",
                "capacity",
                "sivitas_quota",
                "guest_quota",
                "data_label",
            },
            "parking_sessions": {
                "id",
                "sim_id",
                "plate_number",
                "category",
                "vehicle_type",
                "qr_token",
                "entry_time",
                "exit_time",
                "status",
                "tariff_amount",
                "is_offline_synced",
            },
            "offline_buffer": {
                "id",
                "event_type",
                "payload_json",
                "created_at",
                "synced_at",
                "status",
            },
            "audit_logs": {
                "id",
                "timestamp",
                "event_type",
                "actor",
                "plate_number",
                "reason",
                "detail_json",
                "data_label",
            },
        }
        for table_name, required_columns in expected_columns.items():
            columns = {
                row[1]
                for row in connection.execute(
                    f"PRAGMA table_info({table_name})"
                )
            }
            assert required_columns <= columns


def test_database_connection_uses_rows_and_foreign_keys(tmp_path):
    connection = DatabaseManager.get_connection(str(tmp_path / "scps.db"))
    try:
        assert connection.row_factory is sqlite3.Row
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        connection.close()


def test_seed_is_idempotent(tmp_path):
    db_path = str(tmp_path / "scps.db")
    DatabaseManager.init_db(db_path)

    DatabaseManager.seed_vehicles_from_json(db_path, str(DATASET_PATH))
    DatabaseManager.seed_vehicles_from_json(db_path, str(DATASET_PATH))

    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0] == 30
        assert connection.execute(
            "SELECT COUNT(*) FROM sivitas_whitelist"
        ).fetchone()[0] == 20
        assert connection.execute(
            "SELECT capacity, sivitas_quota, guest_quota FROM parking_areas"
        ).fetchone() == (25, 15, 10)
