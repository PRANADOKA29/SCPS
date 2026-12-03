"""Local FastAPI endpoints and web entry point for the SCPS simulator."""

import csv
import io
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from anpr_sim.engine import SimulatedANPREngine
from config import settings
from src.audit_offline import get_pending_offline_events, record_audit_event
from src.db import DatabaseManager
from src.parking_engine import ParkingEngine
from src.plates import is_valid_plate_format, normalize_plate
from src.reconciliation import reconcile_database


class EntryRequest(BaseModel):
    plate_number: str = Field(min_length=1)
    entry_time: datetime | None = None


class ExitRequest(BaseModel):
    identifier: str = Field(min_length=1)
    exit_time: datetime | None = None


class LostTicketRequest(BaseModel):
    plate_number: str = Field(min_length=1)
    operator_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    exit_time: datetime | None = None


class GateOverrideRequest(BaseModel):
    action: str = Field(min_length=1)
    operator_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    plate_number: str | None = None


class ANPRScanRequest(BaseModel):
    preset_id: str = Field(min_length=1)
    plate_number: str | None = None


class OfflineModeRequest(BaseModel):
    enabled: bool


def _rejection_response(
    result: dict[str, Any], status_code: int
) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=result)


def create_app(
    db_path: str | None = None, vehicles_json_path: str | None = None
) -> FastAPI:
    """Create an app with its own local database and simulated vehicle master."""
    database_path = Path(db_path or settings.DB_PATH)
    dataset_path = Path(
        vehicles_json_path
        or settings.PROJECT_ROOT / "data" / "vehicles_sim_30.json"
    )
    database_path.parent.mkdir(parents=True, exist_ok=True)
    DatabaseManager.init_db(str(database_path))
    DatabaseManager.seed_vehicles_from_json(str(database_path), str(dataset_path))
    engine = ParkingEngine(str(database_path))
    anpr_engine = SimulatedANPREngine()

    app = FastAPI(
        title="SCPS Simulator API",
        description=(
            "Prototype akademik lokal. Semua data dan tarif bertanda simulasi."
        ),
        version="0.4.0",
    )
    app.state.db_path = str(database_path)
    app.state.parking_engine = engine

    @app.exception_handler(RequestValidationError)
    def validation_error_handler(
        _request: Any, error: RequestValidationError
    ) -> JSONResponse:
        return _rejection_response(
            {
                "status": "REJECTED",
                "code": "VALIDATION_ERROR",
                "message": "Permintaan tidak valid; periksa seluruh field wajib.",
                "errors": error.errors(),
                "data_label": settings.DATA_LABEL,
            },
            422,
        )

    def status_payload() -> dict[str, Any]:
        occupancy = engine.get_occupancy_summary()
        pending_count = len(get_pending_offline_events(str(database_path)))
        return {
            "status": "ok",
            **occupancy,
            "remaining_quota": {
                "SIVITAS": max(
                    0, engine.sivitas_quota_limit - occupancy["sivitas_count"]
                ),
                "TAMU": max(
                    0, engine.general_quota_limit - occupancy["tamu_count"]
                ),
            },
            "offline_mode": engine.offline_mode,
            "offline_pending_count": pending_count,
            "tariff_disclaimer": settings.TARIFF_DISCLAIMER,
            "data_label": settings.DATA_LABEL,
        }

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @app.get("/admin", include_in_schema=False)
    def admin_index() -> FileResponse:
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"health": "ok", **status_payload()}

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        return status_payload()

    @app.get("/api/admin/reconciliation")
    def admin_reconciliation() -> dict[str, Any]:
        occupancy = engine.get_occupancy_summary()
        return reconcile_database(
            str(database_path), int(occupancy["occupied_total"])
        )

    @app.get("/api/vehicles")
    def vehicles() -> list[dict[str, Any]]:
        connection = DatabaseManager.get_connection(str(database_path))
        try:
            rows = connection.execute(
                """
                SELECT v.sim_id, v.data_label, v.plate_number, v.vehicle_type,
                       v.category, v.holder_label,
                       EXISTS (
                           SELECT 1
                           FROM parking_sessions AS ps
                           WHERE ps.sim_id = v.sim_id AND ps.status = 'IN_PARK'
                       ) AS in_park,
                       (
                           SELECT ps.qr_token
                           FROM parking_sessions AS ps
                           WHERE ps.sim_id = v.sim_id AND ps.status = 'IN_PARK'
                           ORDER BY ps.id DESC
                           LIMIT 1
                       ) AS active_qr_token
                FROM vehicles AS v
                ORDER BY v.sim_id
                """
            ).fetchall()
            return [
                {**dict(row), "in_park": bool(row["in_park"])}
                for row in rows
            ]
        finally:
            connection.close()

    @app.get("/api/anpr/presets")
    def anpr_presets() -> list[dict[str, Any]]:
        return anpr_engine.list_presets()

    @app.post("/api/anpr/scan")
    def anpr_scan(request: ANPRScanRequest) -> Any:
        try:
            detection = anpr_engine.simulate(
                request.preset_id, request.plate_number
            )
        except ValueError as error:
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "INVALID_ANPR_PRESET",
                    "message": str(error),
                    "data_label": settings.DATA_LABEL,
                },
                422,
            )

        plate = detection["plate_detected"]
        gate_lane = (
            "OUT_GATE" if detection["direction"] == "EXIT" else "IN_GATE"
        )
        if detection["confidence_score"] < 85:
            reason = "Keyakinan ANPR di bawah ambang simulasi 85%; gerbang tetap tertutup."
            payload = anpr_engine.decide(
                detection,
                whitelist_verified=False,
                gate_action="STAY_CLOSED",
                reason_message=reason,
            )
            record_audit_event(
                str(database_path),
                "ANPR_LOW_CONFIDENCE",
                plate_number=plate,
                reason=reason,
                detail={
                    "preset_id": request.preset_id,
                    "confidence_score": detection["confidence_score"],
                    "gate_lane": gate_lane,
                    "gate_action": "STAY_CLOSED",
                },
            )
            return {**payload, "status": "REJECTED", "code": "LOW_CONFIDENCE"}

        if not is_valid_plate_format(plate):
            reason = "Format plat tidak valid untuk simulasi ANPR."
            payload = anpr_engine.decide(
                detection,
                whitelist_verified=False,
                gate_action="STAY_CLOSED",
                reason_message=reason,
            )
            record_audit_event(
                str(database_path),
                "INVALID_PLATE_REJECTED",
                plate_number=plate,
                reason=reason,
                detail={
                    "preset_id": request.preset_id,
                    "gate_lane": gate_lane,
                    "gate_action": "STAY_CLOSED",
                },
            )
            return _rejection_response(
                {
                    **payload,
                    "status": "REJECTED",
                    "code": "INVALID_PLATE_FORMAT",
                },
                400,
            )

        normalized_plate = normalize_plate(plate)
        connection = DatabaseManager.get_connection(str(database_path))
        try:
            vehicle = connection.execute(
                """
                SELECT v.sim_id, v.plate_number, v.category,
                       EXISTS (
                           SELECT 1 FROM sivitas_whitelist AS sw
                           WHERE sw.sim_id = v.sim_id
                       ) AS whitelist_verified
                FROM vehicles AS v
                WHERE REPLACE(UPPER(plate_number), ' ', '') = ?
                """,
                (normalized_plate,),
            ).fetchone()
        finally:
            connection.close()

        whitelist_verified = bool(
            vehicle is not None and vehicle["whitelist_verified"]
        )
        if not whitelist_verified:
            reason = "Plat tidak terdaftar pada Sivitas Whitelist ANPR simulasi."
            payload = anpr_engine.decide(
                detection,
                whitelist_verified=False,
                gate_action="STAY_CLOSED",
                reason_message=reason,
            )
            record_audit_event(
                str(database_path),
                "NON_WHITELIST",
                plate_number=plate,
                reason=reason,
                detail={
                    "preset_id": request.preset_id,
                    "gate_lane": gate_lane,
                    "gate_action": "STAY_CLOSED",
                },
            )
            return _rejection_response(
                {**payload, "status": "REJECTED", "code": "NON_WHITELIST"},
                403,
            )

        if detection["direction"] == "EXIT":
            transaction = engine.process_sivitas_exit(
                plate, gate_action="AUTO_OPEN"
            )
            if transaction["status"] == "REJECTED":
                reason = "Tidak ditemukan sesi parkir aktif untuk plat sivitas ini."
                payload = anpr_engine.decide(
                    detection,
                    whitelist_verified=True,
                    gate_action="STAY_CLOSED",
                    reason_message=reason,
                )
                return _rejection_response(
                    {
                        **payload,
                        "status": "REJECTED",
                        "code": "SESSION_NOT_FOUND",
                        "legacy_code": "GHOST_EXIT",
                    },
                    404,
                )
            response_status = 200
        else:
            transaction = engine.process_entry(
                plate, gate_action="AUTO_OPEN"
            )
            if transaction["status"] == "REJECTED":
                if transaction["code"] == "DUPLICATE_ENTRY":
                    response_status = 409
                    code = "DUPLICATE_ENTRY"
                    reason = "Kendaraan sudah memiliki sesi parkir aktif."
                elif transaction.get("reason") == "CATEGORY_QUOTA_REACHED":
                    response_status = 403
                    code = "QUOTA_FULL"
                    reason = "Kuota sivitas simulasi telah penuh."
                else:
                    response_status = 409
                    code = transaction["code"]
                    reason = "Kapasitas area parkir simulasi telah penuh."
                payload = anpr_engine.decide(
                    detection,
                    whitelist_verified=True,
                    gate_action="STAY_CLOSED",
                    reason_message=reason,
                )
                return _rejection_response(
                    {**payload, "status": "REJECTED", "code": code},
                    response_status,
                )
            response_status = 201

        reason = "Sivitas whitelist terverifikasi; gerbang virtual dibuka otomatis."
        payload = anpr_engine.decide(
            detection,
            whitelist_verified=True,
            gate_action="AUTO_OPEN",
            reason_message=reason,
        )
        record_audit_event(
            str(database_path),
            "ANPR_AUTO_GATE_OPEN",
            plate_number=plate,
            reason=reason,
            detail={
                "preset_id": request.preset_id,
                "direction": detection["direction"],
                "transaction_code": transaction["code"],
                "gate_lane": gate_lane,
                "gate_action": "AUTO_OPEN",
            },
        )
        return JSONResponse(
            status_code=response_status,
            content={
                **payload,
                "status": transaction["status"],
                "code": transaction["code"],
                "transaction": transaction,
            },
        )

    @app.post("/api/gate/entry")
    def gate_entry(request: EntryRequest) -> Any:
        if not is_valid_plate_format(request.plate_number):
            reason = "Format plat tidak valid untuk simulasi."
            record_audit_event(
                str(database_path),
                "INVALID_PLATE_REJECTED",
                plate_number=request.plate_number,
                reason=reason,
                detail={
                    "gate_lane": "IN_GATE",
                    "gate_action": "STAY_CLOSED",
                },
            )
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "INVALID_PLATE_FORMAT",
                    "message": reason,
                    "data_label": settings.DATA_LABEL,
                },
                400,
            )
        try:
            result = engine.process_entry(
                request.plate_number, request.entry_time
            )
        except (TypeError, ValueError) as error:
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "VALIDATION_ERROR",
                    "message": str(error),
                    "data_label": settings.DATA_LABEL,
                },
                422,
            )
        if result["status"] == "REJECTED":
            if result.get("reason") == "CATEGORY_QUOTA_REACHED":
                result["code"] = "QUOTA_FULL"
                status_code = 403
            else:
                status_code = 409 if result["code"] in {
                    "DUPLICATE_ENTRY",
                    "AREA_FULL",
                } else 404
            return _rejection_response(result, status_code)
        return JSONResponse(status_code=201, content=result)

    @app.post("/api/gate/exit")
    def gate_exit(request: ExitRequest) -> Any:
        try:
            result = engine.process_exit(
                request.identifier, request.exit_time
            )
        except (TypeError, ValueError) as error:
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "VALIDATION_ERROR",
                    "message": str(error),
                    "data_label": settings.DATA_LABEL,
                },
                422,
            )
        if result["status"] == "REJECTED":
            return _rejection_response(result, 404)
        return result

    @app.post("/api/lost-ticket/resolve")
    def resolve_lost_ticket(request: LostTicketRequest) -> Any:
        if len(request.operator_id.strip()) < 3 or len(request.reason.strip()) < 5:
            validation_reason = (
                "Penyelesaian tiket ditolak: operator minimal 3 karakter dan "
                "alasan minimal 5 karakter."
            )
            record_audit_event(
                str(database_path),
                "LOST_TICKET_REJECTED",
                actor=request.operator_id.strip() or "UNKNOWN_OPERATOR",
                plate_number=request.plate_number,
                reason=validation_reason,
                detail={"cause": "INVALID_OPERATOR_OR_REASON"},
            )
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "VALIDATION_ERROR",
                    "message": validation_reason,
                    "data_label": settings.DATA_LABEL,
                },
                422,
            )
        try:
            result = engine.resolve_lost_ticket(
                request.plate_number,
                request.operator_id,
                request.reason,
                request.exit_time,
            )
        except (TypeError, ValueError) as error:
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "VALIDATION_ERROR",
                    "message": str(error),
                    "data_label": settings.DATA_LABEL,
                },
                422,
            )
        if result["status"] == "REJECTED":
            return _rejection_response(result, 409)
        return result

    @app.post("/api/gate/override")
    def gate_override(request: GateOverrideRequest) -> Any:
        if len(request.operator_id.strip()) < 3 or len(request.reason.strip()) < 5:
            validation_reason = (
                "Override ditolak: operator minimal 3 karakter dan alasan minimal "
                "5 karakter."
            )
            record_audit_event(
                str(database_path),
                "MANUAL_OVERRIDE_REJECTED",
                actor=request.operator_id.strip() or "UNKNOWN_OPERATOR",
                plate_number=request.plate_number,
                reason=validation_reason,
                detail={"action": request.action},
            )
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "VALIDATION_ERROR",
                    "message": validation_reason,
                    "data_label": settings.DATA_LABEL,
                },
                422,
            )
        try:
            return engine.trigger_manual_override(
                request.action,
                request.operator_id,
                request.reason,
                request.plate_number,
            )
        except (TypeError, ValueError) as error:
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "VALIDATION_ERROR",
                    "message": str(error),
                    "data_label": settings.DATA_LABEL,
                },
                422,
            )

    @app.post("/api/admin/reset-demo")
    def reset_demo() -> dict[str, Any]:
        engine.set_offline_mode(False)
        connection = DatabaseManager.get_connection(str(database_path))
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM parking_sessions")
                connection.execute("DELETE FROM offline_buffer")
        finally:
            connection.close()
        audit_id = record_audit_event(
            str(database_path),
            "AUDIT_LOG_RESET",
            actor="ADMIN_SIMULATION",
            reason="Database demo dikembalikan ke kondisi seed awal.",
            detail={"preserved_append_only_audit_history": True},
        )
        return {
            "status": "RESET",
            "audit_id": audit_id,
            "occupancy": engine.get_occupancy_summary(),
            "data_label": settings.DATA_LABEL,
        }

    @app.post("/api/offline/mode")
    def offline_mode(request: OfflineModeRequest) -> dict[str, Any]:
        synced_count = engine.set_offline_mode(request.enabled)
        return {
            "status": "ok",
            "offline_mode": engine.offline_mode,
            "synced_count": synced_count,
            "data_label": settings.DATA_LABEL,
        }

    @app.post("/api/offline/sync")
    def offline_sync() -> Any:
        if engine.offline_mode:
            return _rejection_response(
                {
                    "status": "REJECTED",
                    "code": "OFFLINE_MODE_ACTIVE",
                    "message": "Matikan mode offline sebelum sinkronisasi.",
                    "data_label": settings.DATA_LABEL,
                },
                409,
            )
        return {
            "status": "ok",
            "synced_count": engine.sync_offline_events(),
            "offline_pending_count": len(
                get_pending_offline_events(str(database_path))
            ),
            "data_label": settings.DATA_LABEL,
        }

    @app.get("/api/audit-logs")
    def audit_logs(
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list[dict[str, Any]]:
        connection = DatabaseManager.get_connection(str(database_path))
        try:
            rows = connection.execute(
                """
                SELECT id, timestamp, event_type, actor, plate_number, reason,
                       detail_json, data_label
                FROM audit_logs
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                {
                    "id": row["id"],
                    "timestamp": row["timestamp"],
                    "event_type": row["event_type"],
                    "actor": row["actor"],
                    "plate_number": row["plate_number"],
                    "reason": row["reason"],
                    "detail": json.loads(row["detail_json"]),
                    "data_label": row["data_label"],
                }
                for row in rows
            ]
        finally:
            connection.close()

    @app.get("/api/audit-logs/export.csv")
    def export_audit_logs_csv() -> Response:
        connection = DatabaseManager.get_connection(str(database_path))
        try:
            rows = connection.execute(
                """
                SELECT id, timestamp, event_type, actor, plate_number, reason,
                       detail_json, data_label
                FROM audit_logs
                ORDER BY id
                """
            ).fetchall()
        finally:
            connection.close()

        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerow(
            [
                "id",
                "timestamp",
                "event_type",
                "actor",
                "plate_number",
                "reason",
                "detail_json",
                "data_label",
            ]
        )
        for row in rows:
            values = [row[column] for column in row.keys()]
            writer.writerow(
                [
                    ("'" + value)
                    if isinstance(value, str)
                    and value.lstrip().startswith(("=", "+", "-", "@"))
                    else value
                    for value in values
                ]
            )
        return Response(
            content="\ufeff" + output.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": (
                    'attachment; filename="scps-audit-simulasi.csv"'
                )
            },
        )

    return app
