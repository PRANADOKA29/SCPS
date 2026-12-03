"""Core entry, exit, occupancy, and simulated tariff logic."""

import math
import sqlite3
import uuid
from datetime import datetime
from typing import Any, Mapping

from config import settings
from src.audit_offline import (
    _enqueue_offline_event,
    _insert_audit_event,
    sync_offline_buffer,
)
from src.db import DatabaseManager
from src.plates import normalize_plate


class ParkingEngine:
    """Operate parking sessions against the local SQLite database."""

    def __init__(
        self, db_path: str, config: Mapping[str, Any] | None = None
    ) -> None:
        self.db_path = db_path
        overrides = config or {}
        self.capacity = int(
            overrides.get(
                "DEFAULT_PARKING_CAPACITY", settings.DEFAULT_PARKING_CAPACITY
            )
        )
        self.sivitas_quota_limit = int(
            overrides.get("SIVITAS_QUOTA_LIMIT", settings.SIVITAS_QUOTA_LIMIT)
        )
        self.general_quota_limit = int(
            overrides.get("GENERAL_QUOTA_LIMIT", settings.GENERAL_QUOTA_LIMIT)
        )
        self.data_label = str(overrides.get("DATA_LABEL", settings.DATA_LABEL))
        self.tariff_disclaimer = str(
            overrides.get("TARIFF_DISCLAIMER", settings.TARIFF_DISCLAIMER)
        )
        self.motor_first_hour_fee = int(
            overrides.get("MOTOR_FIRST_HOUR_FEE", settings.MOTOR_FIRST_HOUR_FEE)
        )
        self.motor_next_hour_fee = int(
            overrides.get("MOTOR_NEXT_HOUR_FEE", settings.MOTOR_NEXT_HOUR_FEE)
        )
        self.mobil_first_hour_fee = int(
            overrides.get("MOBIL_FIRST_HOUR_FEE", settings.MOBIL_FIRST_HOUR_FEE)
        )
        self.mobil_next_hour_fee = int(
            overrides.get("MOBIL_NEXT_HOUR_FEE", settings.MOBIL_NEXT_HOUR_FEE)
        )
        self.lost_ticket_penalty = int(
            overrides.get("LOST_TICKET_PENALTY", settings.LOST_TICKET_PENALTY)
        )
        self._offline_mode = False
        if (
            self.capacity <= 0
            or self.sivitas_quota_limit < 0
            or self.general_quota_limit < 0
            or self.sivitas_quota_limit + self.general_quota_limit > self.capacity
        ):
            raise ValueError(
                "Parking capacity and category quotas must be non-negative, "
                "and combined quotas cannot exceed capacity"
            )
        if min(
            self.motor_first_hour_fee,
            self.motor_next_hour_fee,
            self.mobil_first_hour_fee,
            self.mobil_next_hour_fee,
            self.lost_ticket_penalty,
        ) < 0:
            raise ValueError("Simulated tariff amounts cannot be negative")

    @property
    def offline_mode(self) -> bool:
        return self._offline_mode

    def set_offline_mode(self, enabled: bool) -> int:
        """Switch simulated connectivity; sync pending events when going online."""
        if not isinstance(enabled, bool):
            raise TypeError("Offline mode flag must be a bool")
        self._offline_mode = enabled
        if enabled:
            return 0
        return self.sync_offline_events()

    def sync_offline_events(self) -> int:
        """Acknowledge buffered local events after simulated reconnection."""
        return sync_offline_buffer(self.db_path)

    def _record_event(
        self,
        connection: sqlite3.Connection,
        event_type: str,
        actor: str = "SYSTEM",
        plate_number: str | None = None,
        reason: str | None = None,
        detail: Mapping[str, Any] | None = None,
        timestamp: datetime | None = None,
    ) -> int:
        audit_id = _insert_audit_event(
            connection,
            event_type,
            actor,
            plate_number,
            reason,
            detail,
            timestamp,
        )
        if self._offline_mode:
            _enqueue_offline_event(
                connection,
                event_type,
                {
                    "audit_id": audit_id,
                    "actor": actor,
                    "plate_number": plate_number,
                    "reason": reason,
                    "detail": dict(detail or {}),
                    "session_id": (detail or {}).get("session_id"),
                },
                timestamp,
            )
        return audit_id

    @staticmethod
    def _serialize_time(value: datetime) -> str:
        if not isinstance(value, datetime):
            raise TypeError("Parking times must be datetime instances")
        return value.isoformat()

    def _get_occupancy_summary(
        self, connection: sqlite3.Connection
    ) -> dict[str, int | str]:
        rows = connection.execute(
            """
            SELECT category, COUNT(*) AS vehicle_count
            FROM parking_sessions
            WHERE status = 'IN_PARK'
            GROUP BY category
            """
        ).fetchall()
        occupancy = {row["category"]: row["vehicle_count"] for row in rows}
        sivitas_count = occupancy.get("SIVITAS", 0)
        tamu_count = occupancy.get("TAMU", 0)
        occupied_total = sivitas_count + tamu_count
        return {
            "sivitas_count": sivitas_count,
            "tamu_count": tamu_count,
            "occupied_total": occupied_total,
            "available_total": max(0, self.capacity - occupied_total),
            "capacity": self.capacity,
            "data_label": self.data_label,
        }

    def get_occupancy_summary(self) -> dict[str, int | str]:
        """Return live occupancy counts from active parking sessions."""
        connection = DatabaseManager.get_connection(self.db_path)
        try:
            return self._get_occupancy_summary(connection)
        finally:
            connection.close()

    def calculate_simulated_tariff(
        self,
        category: str,
        vehicle_type: str,
        entry_time: datetime,
        exit_time: datetime,
    ) -> dict[str, int | float | str]:
        """Calculate a non-official academic tariff rounded up by each hour."""
        category = category.strip().upper()
        vehicle_type = vehicle_type.strip().upper()
        if category not in {"SIVITAS", "TAMU"}:
            raise ValueError(f"Unsupported parking category: {category!r}")
        if vehicle_type not in {"MOTOR", "MOBIL"}:
            raise ValueError(f"Unsupported vehicle type: {vehicle_type!r}")
        self._serialize_time(entry_time)
        self._serialize_time(exit_time)
        duration_seconds = (exit_time - entry_time).total_seconds()
        if duration_seconds < 0:
            raise ValueError("Exit time cannot be earlier than entry time")

        duration_minutes = duration_seconds / 60
        billed_hours = math.ceil(duration_seconds / 3600) if duration_seconds else 0
        tariff_amount = 0
        if category == "TAMU" and billed_hours:
            if vehicle_type == "MOTOR":
                first_hour_fee = self.motor_first_hour_fee
                next_hour_fee = self.motor_next_hour_fee
            else:
                first_hour_fee = self.mobil_first_hour_fee
                next_hour_fee = self.mobil_next_hour_fee
            tariff_amount = first_hour_fee + (billed_hours - 1) * next_hour_fee

        return {
            "category": category,
            "vehicle_type": vehicle_type,
            "duration_minutes": duration_minutes,
            "billed_hours": billed_hours,
            "tariff_amount": tariff_amount,
            "tariff_disclaimer": self.tariff_disclaimer,
            "data_label": self.data_label,
        }

    def process_entry(
        self,
        plate_number: str,
        entry_time: datetime | None = None,
        *,
        gate_action: str = "OPEN_VALID_TRANSACTION",
    ) -> dict[str, Any]:
        """Register a vehicle entry, enforcing active-session and quota limits."""
        if not isinstance(plate_number, str):
            raise TypeError("Plate number must be a string")
        normalized_plate = normalize_plate(plate_number)
        if not normalized_plate:
            raise ValueError("Plate number cannot be empty")
        entry_time = entry_time or datetime.now()
        serialized_entry_time = self._serialize_time(entry_time)

        connection = DatabaseManager.get_connection(self.db_path)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                vehicle = connection.execute(
                    """
                    SELECT sim_id, plate_number, category, vehicle_type
                    FROM vehicles
                    WHERE REPLACE(UPPER(plate_number), ' ', '') = ?
                    """,
                    (normalized_plate,),
                ).fetchone()
                if vehicle is None:
                    self._record_event(
                        connection,
                        "UNKNOWN_VEHICLE",
                        plate_number=normalized_plate,
                        reason="Vehicle is not registered in the simulated master data",
                        detail={
                            "code": "UNKNOWN_VEHICLE",
                            "gate_lane": "IN_GATE",
                            "gate_action": "STAY_CLOSED",
                        },
                        timestamp=entry_time,
                    )
                    return {
                        "status": "REJECTED",
                        "code": "UNKNOWN_VEHICLE",
                        "plate_number": normalized_plate,
                        "data_label": self.data_label,
                    }

                active_session = connection.execute(
                    """
                    SELECT 1
                    FROM parking_sessions
                    WHERE REPLACE(UPPER(plate_number), ' ', '') = ?
                      AND status = 'IN_PARK'
                    LIMIT 1
                    """,
                    (normalized_plate,),
                ).fetchone()
                if active_session is not None:
                    self._record_event(
                        connection,
                        "DUPLICATE_ENTRY",
                        plate_number=normalized_plate,
                        reason="Vehicle already has an active parking session",
                        detail={
                            "code": "DUPLICATE_ENTRY",
                            "gate_lane": "IN_GATE",
                            "gate_action": "STAY_CLOSED",
                        },
                        timestamp=entry_time,
                    )
                    return {
                        "status": "REJECTED",
                        "code": "DUPLICATE_ENTRY",
                        "plate_number": normalized_plate,
                        "data_label": self.data_label,
                    }

                occupancy = self._get_occupancy_summary(connection)
                if occupancy["occupied_total"] >= self.capacity:
                    self._record_event(
                        connection,
                        "AREA_FULL",
                        plate_number=normalized_plate,
                        reason="Parking area has reached its total capacity",
                        detail={
                            "code": "AREA_FULL",
                            "reason": "CAPACITY_REACHED",
                            "occupancy": occupancy,
                            "gate_lane": "IN_GATE",
                            "gate_action": "STAY_CLOSED",
                        },
                        timestamp=entry_time,
                    )
                    return {
                        "status": "REJECTED",
                        "code": "AREA_FULL",
                        "reason": "CAPACITY_REACHED",
                        "plate_number": normalized_plate,
                        "occupancy": occupancy,
                        "data_label": self.data_label,
                    }

                category = vehicle["category"]
                category_count = occupancy[
                    "sivitas_count" if category == "SIVITAS" else "tamu_count"
                ]
                category_limit = (
                    self.sivitas_quota_limit
                    if category == "SIVITAS"
                    else self.general_quota_limit
                )
                if category_count >= category_limit:
                    self._record_event(
                        connection,
                        "AREA_FULL",
                        plate_number=normalized_plate,
                        reason=f"{category} parking quota has been reached",
                        detail={
                            "code": "AREA_FULL",
                            "reason": "CATEGORY_QUOTA_REACHED",
                            "category": category,
                            "occupancy": occupancy,
                            "gate_lane": "IN_GATE",
                            "gate_action": "STAY_CLOSED",
                        },
                        timestamp=entry_time,
                    )
                    return {
                        "status": "REJECTED",
                        "code": "AREA_FULL",
                        "reason": "CATEGORY_QUOTA_REACHED",
                        "category": category,
                        "plate_number": normalized_plate,
                        "occupancy": occupancy,
                        "data_label": self.data_label,
                    }

                qr_token = (
                    f"QR-SIM-{uuid.uuid4().hex}"
                    if category == "TAMU"
                    else None
                )
                cursor = connection.execute(
                    """
                    INSERT INTO parking_sessions (
                        sim_id,
                        plate_number,
                        category,
                        vehicle_type,
                        qr_token,
                        entry_time,
                        status,
                        is_offline_synced
                    ) VALUES (?, ?, ?, ?, ?, ?, 'IN_PARK', ?)
                    """,
                    (
                        vehicle["sim_id"],
                        vehicle["plate_number"],
                        category,
                        vehicle["vehicle_type"],
                        qr_token,
                        serialized_entry_time,
                        int(not self._offline_mode),
                    ),
                )
                session_id = int(cursor.lastrowid)
                self._record_event(
                    connection,
                    "ENTRY_RECORDED",
                    plate_number=vehicle["plate_number"],
                    detail={
                        "session_id": session_id,
                        "sim_id": vehicle["sim_id"],
                        "category": category,
                        "vehicle_type": vehicle["vehicle_type"],
                        "qr_token": qr_token,
                        "gate_lane": "IN_GATE",
                        "gate_action": gate_action,
                    },
                    timestamp=entry_time,
                )
                updated_occupancy = self._get_occupancy_summary(connection)
                return {
                    "status": "ACCEPTED",
                    "code": "ENTRY_RECORDED",
                    "sim_id": vehicle["sim_id"],
                    "plate_number": vehicle["plate_number"],
                    "category": category,
                    "vehicle_type": vehicle["vehicle_type"],
                    "qr_token": qr_token,
                    "entry_time": serialized_entry_time,
                    "tariff_amount": 0,
                    "occupancy": updated_occupancy,
                    "remaining_quota": {
                        "SIVITAS": max(
                            0,
                            self.sivitas_quota_limit
                            - updated_occupancy["sivitas_count"],
                        ),
                        "TAMU": max(
                            0,
                            self.general_quota_limit
                            - updated_occupancy["tamu_count"],
                        ),
                    },
                    "data_label": self.data_label,
                }
        finally:
            connection.close()

    def process_sivitas_exit(
        self,
        plate_number: str,
        exit_time: datetime | None = None,
        *,
        gate_action: str = "OPEN_VALID_TRANSACTION",
    ) -> dict[str, Any]:
        """Close a sivitas session without a simulated charge."""
        normalized_plate = normalize_plate(plate_number)
        if not normalized_plate:
            raise ValueError("Plate number cannot be empty")
        exit_time = exit_time or datetime.now()
        serialized_exit_time = self._serialize_time(exit_time)

        connection = DatabaseManager.get_connection(self.db_path)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                session = connection.execute(
                    """
                    SELECT id, plate_number, entry_time
                    FROM parking_sessions
                    WHERE REPLACE(UPPER(plate_number), ' ', '') = ?
                      AND category = 'SIVITAS'
                      AND status = 'IN_PARK'
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (normalized_plate,),
                ).fetchone()
                if session is None:
                    self._record_event(
                        connection,
                        "ACTIVE_SESSION_NOT_FOUND",
                        plate_number=normalized_plate,
                        reason="No active sivitas session matches the detected plate",
                        detail={
                            "code": "ACTIVE_SESSION_NOT_FOUND",
                            "gate_lane": "OUT_GATE",
                            "gate_action": "STAY_CLOSED",
                        },
                        timestamp=exit_time,
                    )
                    return {
                        "status": "REJECTED",
                        "code": "SESSION_NOT_FOUND",
                        "legacy_code": "ACTIVE_SESSION_NOT_FOUND",
                        "plate_number": normalized_plate,
                        "data_label": self.data_label,
                    }

                connection.execute(
                    """
                    UPDATE parking_sessions
                    SET exit_time = ?, status = 'COMPLETED', tariff_amount = 0,
                        is_offline_synced = ?
                    WHERE id = ? AND status = 'IN_PARK'
                    """,
                    (
                        serialized_exit_time,
                        int(not self._offline_mode),
                        session["id"],
                    ),
                )
                self._record_event(
                    connection,
                    "EXIT_RECORDED",
                    plate_number=session["plate_number"],
                    detail={
                        "session_id": session["id"],
                        "tariff_amount": 0,
                        "data_label": self.data_label,
                        "gate_lane": "OUT_GATE",
                        "gate_action": gate_action,
                    },
                    timestamp=exit_time,
                )
                return {
                    "status": "COMPLETED",
                    "code": "EXIT_RECORDED",
                    "plate_number": session["plate_number"],
                    "entry_time": session["entry_time"],
                    "exit_time": serialized_exit_time,
                    "session_status": "COMPLETED",
                    "tariff_amount": 0,
                    "occupancy": self._get_occupancy_summary(connection),
                    "data_label": self.data_label,
                }
        finally:
            connection.close()

    def process_exit(
        self,
        identifier: str,
        exit_time: datetime | None = None,
        *,
        gate_action: str = "OPEN_VALID_TRANSACTION",
    ) -> dict[str, Any]:
        """Complete an active session found by guest QR token or plate number."""
        if not isinstance(identifier, str):
            raise TypeError("Session identifier must be a string")
        raw_identifier = identifier.strip()
        normalized_identifier = normalize_plate(identifier)
        if not normalized_identifier:
            raise ValueError("Session identifier cannot be empty")
        exit_time = exit_time or datetime.now()
        serialized_exit_time = self._serialize_time(exit_time)

        connection = DatabaseManager.get_connection(self.db_path)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                session = connection.execute(
                    """
                    SELECT id, plate_number, category, vehicle_type, qr_token,
                           entry_time
                    FROM parking_sessions
                    WHERE status = 'IN_PARK'
                      AND (
                          qr_token = ?
                          OR REPLACE(UPPER(plate_number), ' ', '') = ?
                      )
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (raw_identifier, normalized_identifier),
                ).fetchone()
                if session is None:
                    self._record_event(
                        connection,
                        "ACTIVE_SESSION_NOT_FOUND",
                        reason="No active session matches the supplied identifier",
                        detail={
                            "code": "ACTIVE_SESSION_NOT_FOUND",
                            "identifier": normalized_identifier,
                            "gate_lane": "OUT_GATE",
                            "gate_action": "STAY_CLOSED",
                        },
                        timestamp=exit_time,
                    )
                    return {
                        "status": "REJECTED",
                        "code": "SESSION_NOT_FOUND",
                        "legacy_code": "ACTIVE_SESSION_NOT_FOUND",
                        "identifier": normalized_identifier,
                        "data_label": self.data_label,
                    }

                entry_time = datetime.fromisoformat(session["entry_time"])
                tariff = self.calculate_simulated_tariff(
                    session["category"],
                    session["vehicle_type"],
                    entry_time,
                    exit_time,
                )
                connection.execute(
                    """
                    UPDATE parking_sessions
                    SET exit_time = ?,
                        status = 'COMPLETED',
                        tariff_amount = ?,
                        is_offline_synced = ?
                    WHERE id = ? AND status = 'IN_PARK'
                    """,
                    (
                        serialized_exit_time,
                        tariff["tariff_amount"],
                        int(not self._offline_mode),
                        session["id"],
                    ),
                )
                self._record_event(
                    connection,
                    "EXIT_RECORDED",
                    plate_number=session["plate_number"],
                    detail={
                        "session_id": session["id"],
                        "tariff_amount": tariff["tariff_amount"],
                        "billed_hours": tariff["billed_hours"],
                        "gate_lane": "OUT_GATE",
                        "gate_action": gate_action,
                    },
                    timestamp=exit_time,
                )
                return {
                    "status": "COMPLETED",
                    "code": "EXIT_RECORDED",
                    "plate_number": session["plate_number"],
                    "category": session["category"],
                    "vehicle_type": session["vehicle_type"],
                    "qr_token": session["qr_token"],
                    "entry_time": session["entry_time"],
                    "exit_time": serialized_exit_time,
                    "session_status": "COMPLETED",
                    **tariff,
                    "occupancy": self._get_occupancy_summary(connection),
                    "data_label": self.data_label,
                }
        finally:
            connection.close()

    def resolve_lost_ticket(
        self,
        plate_number: str,
        operator_id: str,
        reason: str,
        exit_time: datetime | None = None,
    ) -> dict[str, Any]:
        """Resolve a lost guest ticket with a simulated penalty and audit entry."""
        if not isinstance(plate_number, str) or not plate_number.strip():
            raise ValueError("Plate number cannot be empty")
        if not isinstance(operator_id, str) or not operator_id.strip():
            raise ValueError("Operator ID cannot be empty")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A reason is required to resolve a lost ticket")
        normalized_plate = normalize_plate(plate_number)
        reason = reason.strip()
        exit_time = exit_time or datetime.now()
        serialized_exit_time = self._serialize_time(exit_time)

        connection = DatabaseManager.get_connection(self.db_path)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                session = connection.execute(
                    """
                    SELECT id, plate_number, category, vehicle_type, entry_time
                    FROM parking_sessions
                    WHERE REPLACE(UPPER(plate_number), ' ', '') = ?
                      AND status = 'IN_PARK'
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (normalized_plate,),
                ).fetchone()
                if session is None or session["category"] != "TAMU":
                    self._record_event(
                        connection,
                        "LOST_TICKET_REJECTED",
                        actor=operator_id,
                        plate_number=normalized_plate,
                        reason=reason,
                        detail={
                            "code": "LOST_TICKET_NOT_ELIGIBLE",
                            "cause": (
                                "NO_ACTIVE_GUEST_SESSION"
                                if session is None
                                else "SIVITAS_NOT_ELIGIBLE"
                            ),
                        },
                        timestamp=exit_time,
                    )
                    return {
                        "status": "REJECTED",
                        "code": "LOST_TICKET_NOT_ELIGIBLE",
                        "plate_number": normalized_plate,
                        "data_label": self.data_label,
                    }

                entry_time = datetime.fromisoformat(session["entry_time"])
                tariff = self.calculate_simulated_tariff(
                    session["category"],
                    session["vehicle_type"],
                    entry_time,
                    exit_time,
                )
                total_amount = (
                    int(tariff["tariff_amount"]) + self.lost_ticket_penalty
                )
                connection.execute(
                    """
                    UPDATE parking_sessions
                    SET exit_time = ?,
                        status = 'LOST_TICKET_RESOLVED',
                        tariff_amount = ?,
                        is_offline_synced = ?
                    WHERE id = ? AND status = 'IN_PARK'
                    """,
                    (
                        serialized_exit_time,
                        total_amount,
                        int(not self._offline_mode),
                        session["id"],
                    ),
                )
                self._record_event(
                    connection,
                    "LOST_TICKET_RESOLVED",
                    actor=operator_id,
                    plate_number=session["plate_number"],
                    reason=reason,
                    detail={
                        "session_id": session["id"],
                        "base_tariff_amount": tariff["tariff_amount"],
                        "lost_ticket_penalty": self.lost_ticket_penalty,
                        "tariff_amount": total_amount,
                        "tariff_disclaimer": self.tariff_disclaimer,
                    },
                    timestamp=exit_time,
                )
                return {
                    "status": "LOST_TICKET_RESOLVED",
                    "code": "LOST_TICKET_RESOLVED",
                    "plate_number": session["plate_number"],
                    "category": session["category"],
                    "vehicle_type": session["vehicle_type"],
                    "entry_time": session["entry_time"],
                    "exit_time": serialized_exit_time,
                    "session_status": "LOST_TICKET_RESOLVED",
                    **tariff,
                    "base_tariff_amount": tariff["tariff_amount"],
                    "lost_ticket_penalty": self.lost_ticket_penalty,
                    "tariff_amount": total_amount,
                    "reason": reason,
                    "actor": operator_id.strip(),
                    "occupancy": self._get_occupancy_summary(connection),
                    "data_label": self.data_label,
                }
        finally:
            connection.close()

    def trigger_manual_override(
        self,
        action: str,
        operator_id: str,
        reason: str,
        plate_number: str | None = None,
        timestamp: datetime | None = None,
    ) -> dict[str, Any]:
        """Record a simulated manual gate action; no physical gate is controlled."""
        if not isinstance(action, str) or not action.strip():
            raise ValueError("Manual override action cannot be empty")
        if not isinstance(operator_id, str) or not operator_id.strip():
            raise ValueError("Operator ID cannot be empty")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A reason is required for manual gate override")
        if plate_number is not None and not isinstance(plate_number, str):
            raise TypeError("Plate number must be a string")
        normalized_plate = (
            normalize_plate(plate_number) if plate_number is not None else None
        )
        normalized_plate = normalized_plate or None
        action = action.strip().upper()
        operator_id = operator_id.strip()
        reason = reason.strip()
        timestamp_value = timestamp or datetime.now()
        serialized_timestamp = self._serialize_time(timestamp_value)

        connection = DatabaseManager.get_connection(self.db_path)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                audit_id = self._record_event(
                    connection,
                    "MANUAL_GATE_OVERRIDE",
                    actor=operator_id,
                    plate_number=normalized_plate,
                    reason=reason,
                    detail={"action": action},
                    timestamp=timestamp_value,
                )
                return {
                    "status": "RECORDED",
                    "code": "MANUAL_OVERRIDE_RECORDED",
                    "event_type": "MANUAL_GATE_OVERRIDE",
                    "action": action,
                    "actor": operator_id,
                    "plate_number": normalized_plate,
                    "reason": reason,
                    "timestamp": serialized_timestamp,
                    "audit_id": audit_id,
                    "data_label": self.data_label,
                }
        finally:
            connection.close()
