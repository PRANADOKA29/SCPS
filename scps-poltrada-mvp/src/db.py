"""SQLite schema and seed helpers for the local SCPS prototype."""

import json
import sqlite3
from pathlib import Path
from typing import Any

from config.settings import (
    DATA_LABEL,
    DEFAULT_PARKING_CAPACITY,
    GENERAL_QUOTA_LIMIT,
    SIVITAS_QUOTA_LIMIT,
)


class DatabaseManager:
    """Create the local schema and load the simulated vehicle master data."""

    @staticmethod
    def get_connection(db_path: str) -> sqlite3.Connection:
        connection = sqlite3.connect(db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def init_db(db_path: str) -> None:
        connection = DatabaseManager.get_connection(db_path)
        try:
            connection.executescript(
                """
                BEGIN;
                CREATE TABLE IF NOT EXISTS vehicles (
                    sim_id TEXT PRIMARY KEY NOT NULL,
                    data_label TEXT NOT NULL,
                    plate_number TEXT NOT NULL UNIQUE,
                    vehicle_type TEXT NOT NULL
                        CHECK (vehicle_type IN ('MOTOR', 'MOBIL')),
                    category TEXT NOT NULL
                        CHECK (category IN ('SIVITAS', 'TAMU')),
                    holder_label TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sivitas_whitelist (
                    sim_id TEXT PRIMARY KEY NOT NULL
                        REFERENCES vehicles(sim_id) ON DELETE CASCADE,
                    data_label TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS parking_areas (
                    area_id TEXT PRIMARY KEY NOT NULL,
                    capacity INTEGER NOT NULL CHECK (capacity > 0),
                    sivitas_quota INTEGER NOT NULL CHECK (sivitas_quota >= 0),
                    guest_quota INTEGER NOT NULL CHECK (guest_quota >= 0),
                    data_label TEXT NOT NULL,
                    CHECK (sivitas_quota + guest_quota = capacity)
                );

                CREATE TABLE IF NOT EXISTS parking_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sim_id TEXT NOT NULL REFERENCES vehicles(sim_id),
                    plate_number TEXT NOT NULL,
                    category TEXT NOT NULL
                        CHECK (category IN ('SIVITAS', 'TAMU')),
                    vehicle_type TEXT NOT NULL
                        CHECK (vehicle_type IN ('MOTOR', 'MOBIL')),
                    qr_token TEXT UNIQUE,
                    entry_time TEXT NOT NULL,
                    exit_time TEXT,
                    status TEXT NOT NULL DEFAULT 'IN_PARK'
                        CHECK (status IN (
                            'IN_PARK',
                            'COMPLETED',
                            'LOST_TICKET_RESOLVED'
                        )),
                    tariff_amount INTEGER NOT NULL DEFAULT 0
                        CHECK (tariff_amount >= 0),
                    is_offline_synced INTEGER NOT NULL DEFAULT 0
                        CHECK (is_offline_synced IN (0, 1))
                );

                CREATE TABLE IF NOT EXISTS offline_buffer (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    synced_at TEXT,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (status IN ('PENDING', 'SYNCED'))
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    plate_number TEXT,
                    reason TEXT,
                    detail_json TEXT NOT NULL DEFAULT '{}',
                    data_label TEXT NOT NULL
                );

                CREATE TRIGGER IF NOT EXISTS audit_logs_no_update
                BEFORE UPDATE ON audit_logs
                BEGIN
                    SELECT RAISE(ABORT, 'audit_logs are append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS audit_logs_no_delete
                BEFORE DELETE ON audit_logs
                BEGIN
                    SELECT RAISE(ABORT, 'audit_logs are append-only');
                END;
                COMMIT;
                """
            )
            with connection:
                connection.execute(
                    """
                    INSERT INTO parking_areas (
                        area_id, capacity, sivitas_quota, guest_quota, data_label
                    ) VALUES ('SCPS-SIM-AREA-01', ?, ?, ?, ?)
                    ON CONFLICT(area_id) DO UPDATE SET
                        capacity = excluded.capacity,
                        sivitas_quota = excluded.sivitas_quota,
                        guest_quota = excluded.guest_quota,
                        data_label = excluded.data_label
                    """,
                    (
                        DEFAULT_PARKING_CAPACITY,
                        SIVITAS_QUOTA_LIMIT,
                        GENERAL_QUOTA_LIMIT,
                        DATA_LABEL,
                    ),
                )
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def seed_vehicles_from_json(db_path: str, json_path: str) -> None:
        with Path(json_path).open(encoding="utf-8") as dataset_file:
            vehicles: Any = json.load(dataset_file)

        if not isinstance(vehicles, list):
            raise ValueError("Vehicle dataset must be a JSON array")

        required_fields = {
            "sim_id",
            "data_label",
            "plate_number",
            "vehicle_type",
            "category",
            "holder_label",
        }
        rows = []
        for index, vehicle in enumerate(vehicles):
            if not isinstance(vehicle, dict):
                raise ValueError(f"Vehicle at index {index} must be a JSON object")
            missing_fields = required_fields.difference(vehicle)
            if missing_fields:
                raise ValueError(
                    f"Vehicle at index {index} is missing fields: "
                    f"{', '.join(sorted(missing_fields))}"
                )
            if any(
                not isinstance(vehicle[field], str) or not vehicle[field].strip()
                for field in required_fields
            ):
                raise ValueError(
                    f"Vehicle at index {index} contains an empty or non-string field"
                )
            if vehicle["data_label"] != DATA_LABEL:
                raise ValueError(
                    f"Vehicle at index {index} must use data label {DATA_LABEL!r}"
                )
            if vehicle["vehicle_type"] not in {"MOTOR", "MOBIL"}:
                raise ValueError(f"Vehicle at index {index} has an invalid type")
            if vehicle["category"] not in {"SIVITAS", "TAMU"}:
                raise ValueError(f"Vehicle at index {index} has an invalid category")
            rows.append(
                tuple(
                    vehicle[field]
                    for field in (
                        "sim_id",
                        "data_label",
                        "plate_number",
                        "vehicle_type",
                        "category",
                        "holder_label",
                    )
                )
            )

        connection = DatabaseManager.get_connection(db_path)
        try:
            with connection:
                connection.executemany(
                    """
                    INSERT INTO vehicles (
                        sim_id,
                        data_label,
                        plate_number,
                        vehicle_type,
                        category,
                        holder_label
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(sim_id) DO UPDATE SET
                        data_label = excluded.data_label,
                        plate_number = excluded.plate_number,
                        vehicle_type = excluded.vehicle_type,
                        category = excluded.category,
                        holder_label = excluded.holder_label
                    """,
                    rows,
                )
                connection.execute(
                    """
                    DELETE FROM sivitas_whitelist
                    WHERE sim_id NOT IN (
                        SELECT sim_id FROM vehicles WHERE category = 'SIVITAS'
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO sivitas_whitelist (sim_id, data_label)
                    SELECT sim_id, data_label
                    FROM vehicles
                    WHERE category = 'SIVITAS'
                    ON CONFLICT(sim_id) DO UPDATE SET
                        data_label = excluded.data_label
                    """
                )
        finally:
            connection.close()
