"""Append-only audit records and simulated offline event synchronization."""

import json
import sqlite3
from datetime import datetime
from typing import Any, Mapping

from config.settings import DATA_LABEL
from src.db import DatabaseManager


_REASON_REQUIRED_EVENTS = {
    "ACTIVE_SESSION_NOT_FOUND",
    "ANPR_LOW_CONFIDENCE",
    "AREA_FULL",
    "AUDIT_LOG_RESET",
    "DUPLICATE_ENTRY",
    "INVALID_PLATE_REJECTED",
    "LOST_TICKET_REJECTED",
    "LOST_TICKET_RESOLVED",
    "MANUAL_GATE_OVERRIDE",
    "MANUAL_OVERRIDE_REJECTED",
    "NON_WHITELIST",
    "UNKNOWN_VEHICLE",
}


def _normalize_event(event_type: str, actor: str) -> tuple[str, str]:
    if not isinstance(event_type, str) or not event_type.strip():
        raise ValueError("Audit event type cannot be empty")
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError("Audit actor cannot be empty")
    return event_type.strip().upper(), actor.strip()


def _serialize_timestamp(timestamp: datetime | None) -> str:
    timestamp = timestamp or datetime.now()
    if not isinstance(timestamp, datetime):
        raise TypeError("Audit timestamps must be datetime instances")
    return timestamp.isoformat()


def _validate_reason(event_type: str, reason: str | None) -> str | None:
    if reason is None:
        if event_type in _REASON_REQUIRED_EVENTS:
            raise ValueError(f"A reason is required for {event_type}")
        return None
    if not isinstance(reason, str):
        raise TypeError("Audit reason must be a string")
    normalized_reason = reason.strip()
    if not normalized_reason and event_type in _REASON_REQUIRED_EVENTS:
        raise ValueError(f"A reason is required for {event_type}")
    return normalized_reason or None


def _insert_audit_event(
    connection: sqlite3.Connection,
    event_type: str,
    actor: str = "SYSTEM",
    plate_number: str | None = None,
    reason: str | None = None,
    detail: Mapping[str, Any] | None = None,
    timestamp: datetime | None = None,
) -> int:
    event_type, actor = _normalize_event(event_type, actor)
    reason = _validate_reason(event_type, reason)
    if plate_number is not None:
        if not isinstance(plate_number, str):
            raise TypeError("Audit plate number must be a string")
        plate_number = plate_number.strip().upper() or None
    detail_json = json.dumps(
        dict(detail or {}),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    cursor = connection.execute(
        """
        INSERT INTO audit_logs (
            timestamp,
            event_type,
            actor,
            plate_number,
            reason,
            detail_json,
            data_label
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _serialize_timestamp(timestamp),
            event_type,
            actor,
            plate_number,
            reason,
            detail_json,
            DATA_LABEL,
        ),
    )
    return int(cursor.lastrowid)


def record_audit_event(
    db_path: str,
    event_type: str,
    actor: str = "SYSTEM",
    plate_number: str | None = None,
    reason: str | None = None,
    detail: Mapping[str, Any] | None = None,
    timestamp: datetime | None = None,
) -> int:
    """Append one audit record and return its row ID."""
    connection = DatabaseManager.get_connection(db_path)
    try:
        with connection:
            return _insert_audit_event(
                connection,
                event_type,
                actor,
                plate_number,
                reason,
                detail,
                timestamp,
            )
    finally:
        connection.close()


def _enqueue_offline_event(
    connection: sqlite3.Connection,
    event_type: str,
    payload: Mapping[str, Any],
    created_at: datetime | None = None,
) -> int:
    if not isinstance(event_type, str) or not event_type.strip():
        raise ValueError("Offline event type cannot be empty")
    if not isinstance(payload, Mapping):
        raise TypeError("Offline event payload must be a mapping")
    event_type = event_type.strip().upper()
    payload_json = json.dumps(
        {**dict(payload), "data_label": DATA_LABEL},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    cursor = connection.execute(
        """
        INSERT INTO offline_buffer (event_type, payload_json, created_at, status)
        VALUES (?, ?, ?, 'PENDING')
        """,
        (event_type, payload_json, _serialize_timestamp(created_at)),
    )
    return int(cursor.lastrowid)


def enqueue_offline_event(
    db_path: str,
    event_type: str,
    payload: Mapping[str, Any],
    created_at: datetime | None = None,
) -> int:
    """Persist a simulated offline event as pending and return its row ID."""
    connection = DatabaseManager.get_connection(db_path)
    try:
        with connection:
            return _enqueue_offline_event(connection, event_type, payload, created_at)
    finally:
        connection.close()


def get_pending_offline_events(db_path: str) -> list[dict[str, Any]]:
    """Return pending offline events in creation order with decoded payloads."""
    connection = DatabaseManager.get_connection(db_path)
    try:
        rows = connection.execute(
            """
            SELECT id, event_type, payload_json, created_at, synced_at, status
            FROM offline_buffer
            WHERE status = 'PENDING'
            ORDER BY id
            """
        ).fetchall()
        return [
            {
                "id": row["id"],
                "event_type": row["event_type"],
                "payload_json": row["payload_json"],
                "payload": json.loads(row["payload_json"]),
                "created_at": row["created_at"],
                "synced_at": row["synced_at"],
                "status": row["status"],
            }
            for row in rows
        ]
    finally:
        connection.close()


def sync_offline_buffer(db_path: str) -> int:
    """Simulate reconnection by acknowledging all pending local buffer events."""
    connection = DatabaseManager.get_connection(db_path)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            pending = connection.execute(
                """
                SELECT id, payload_json
                FROM offline_buffer
                WHERE status = 'PENDING'
                ORDER BY id
                """
            ).fetchall()
            synced_at = datetime.now().isoformat()
            for event in pending:
                payload = json.loads(event["payload_json"])
                session_id = payload.get("session_id")
                if session_id is not None:
                    connection.execute(
                        """
                        UPDATE parking_sessions
                        SET is_offline_synced = 1
                        WHERE id = ?
                        """,
                        (session_id,),
                    )
                connection.execute(
                    """
                    UPDATE offline_buffer
                    SET status = 'SYNCED', synced_at = ?
                    WHERE id = ? AND status = 'PENDING'
                    """,
                    (synced_at, event["id"]),
                )
            if pending:
                _insert_audit_event(
                    connection,
                    "OFFLINE_BUFFER_SYNCED",
                    detail={
                        "synced_count": len(pending),
                        "event_ids": [event["id"] for event in pending],
                    },
                    timestamp=datetime.fromisoformat(synced_at),
                )
            return len(pending)
    finally:
        connection.close()
