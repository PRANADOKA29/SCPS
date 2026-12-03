"""Plate normalization and simulated Indonesian plate-format validation."""

import re


_PLATE_FORMAT = re.compile(r"^[A-Z]{1,2}\d{1,4}[A-Z]{1,3}$")


def normalize_plate(raw_plate: str) -> str:
    """Normalize a plate by removing all whitespace and uppercasing it."""
    if not isinstance(raw_plate, str):
        raise TypeError("Plate number must be a string")
    return re.sub(r"\s+", "", raw_plate).upper()


def is_valid_plate_format(raw_plate: str) -> bool:
    """Validate the plate format used by the local simulation."""
    return bool(_PLATE_FORMAT.fullmatch(normalize_plate(raw_plate)))
