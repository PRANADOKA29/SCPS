"""Deterministic simulated camera and whitelist presentation payloads."""

from typing import Any

from config.settings import DATA_LABEL


_PRESETS: dict[str, dict[str, Any]] = {
    "SIVITAS_WHITELIST_VALID": {
        "label": "Sivitas Whitelist Valid",
        "plate_detected": "DK 1001 PB",
        "confidence_score": 98.7,
        "direction": "ENTRY",
    },
    "SIVITAS_EXIT": {
        "label": "Sivitas Keluar",
        "plate_detected": "DK 1001 PB",
        "confidence_score": 97.9,
        "direction": "EXIT",
    },
    "GUEST_NON_WHITELIST": {
        "label": "Tamu Non-Whitelist",
        "plate_detected": "B 1102 KBH",
        "confidence_score": 96.2,
        "direction": "ENTRY",
    },
    "LOW_CONFIDENCE": {
        "label": "Plat Buram / Low Confidence",
        "plate_detected": "DK 1001 PB",
        "confidence_score": 72.4,
        "direction": "ENTRY",
    },
}


class SimulatedANPREngine:
    """Return repeatable OCR-like detections without camera or hardware access."""

    @staticmethod
    def list_presets() -> list[dict[str, Any]]:
        return [
            {
                "preset_id": preset_id,
                **preset,
                "data_label": DATA_LABEL,
            }
            for preset_id, preset in _PRESETS.items()
        ]

    @staticmethod
    def simulate(
        preset_id: str, plate_override: str | None = None
    ) -> dict[str, Any]:
        """Produce a detection payload for one named simulation preset."""
        if preset_id not in _PRESETS:
            raise ValueError(f"Unknown ANPR simulation preset: {preset_id}")
        preset = _PRESETS[preset_id]
        plate = preset["plate_detected"] if plate_override is None else plate_override
        if not isinstance(plate, str) or not plate.strip():
            raise ValueError("Detected plate cannot be empty")
        return {
            "preset_id": preset_id,
            "plate_detected": plate.strip(),
            "confidence_score": preset["confidence_score"],
            "bounding_box_status": "YELLOW_LOW_CONFIDENCE",
            "whitelist_verified": False,
            "gate_action": "STAY_CLOSED",
            "reason_message": "Deteksi ANPR belum diproses.",
            "direction": preset["direction"],
            "data_label": DATA_LABEL,
        }

    @staticmethod
    def decide(
        detection: dict[str, Any],
        *,
        whitelist_verified: bool,
        gate_action: str,
        reason_message: str,
    ) -> dict[str, Any]:
        confidence = float(detection["confidence_score"])
        if confidence < 85:
            bounding_box_status = "YELLOW_LOW_CONFIDENCE"
        elif whitelist_verified and gate_action == "AUTO_OPEN":
            bounding_box_status = "GREEN_WHITELIST"
        else:
            bounding_box_status = "RED_REJECTED"
        return {
            **detection,
            "bounding_box_status": bounding_box_status,
            "whitelist_verified": whitelist_verified,
            "gate_action": gate_action,
            "reason_message": reason_message,
            "data_label": DATA_LABEL,
        }
