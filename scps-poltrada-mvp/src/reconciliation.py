"""Reconcile active sessions against the append-only transaction audit trail."""

from typing import Any

from config.settings import DATA_LABEL
from src.db import DatabaseManager


def reconcile_database(db_path: str, current_occupied: int) -> dict[str, Any]:
    """Compare active-session count, application occupancy, and audit balance."""
    connection = DatabaseManager.get_connection(db_path)
    try:
        active_session_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM parking_sessions WHERE status = 'IN_PARK'"
            ).fetchone()[0]
        )
        latest_reset_audit_id = connection.execute(
            """
            SELECT COALESCE(MAX(id), 0)
            FROM audit_logs
            WHERE event_type = 'AUDIT_LOG_RESET'
            """
        ).fetchone()[0]
        transaction_counts = connection.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN event_type = 'ENTRY_RECORDED' THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN event_type IN (
                    'EXIT_RECORDED', 'LOST_TICKET_RESOLVED'
                ) THEN 1 ELSE 0 END), 0)
            FROM audit_logs
            WHERE id > ?
            """,
            (latest_reset_audit_id,),
        ).fetchone()
        all_event_rows = connection.execute(
            """
            SELECT event_type, COUNT(*) AS event_count
            FROM audit_logs
            GROUP BY event_type
            """
        ).fetchall()
    finally:
        connection.close()

    audit_entry_count = int(transaction_counts[0])
    audit_exit_count = int(transaction_counts[1])
    audit_net_occupied = audit_entry_count - audit_exit_count
    session_count_matches = active_session_count == current_occupied
    audit_balance_matches = active_session_count == audit_net_occupied
    return {
        "current_occupied": current_occupied,
        "active_session_count": active_session_count,
        "audit_entry_count_since_reset": audit_entry_count,
        "audit_exit_count_since_reset": audit_exit_count,
        "audit_net_occupied_since_reset": audit_net_occupied,
        "latest_reset_audit_id": latest_reset_audit_id,
        "session_count_matches": session_count_matches,
        "audit_balance_matches": audit_balance_matches,
        "reconciled": session_count_matches and audit_balance_matches,
        "audit_event_counts": {
            row["event_type"]: int(row["event_count"]) for row in all_event_rows
        },
        "data_label": DATA_LABEL,
    }
