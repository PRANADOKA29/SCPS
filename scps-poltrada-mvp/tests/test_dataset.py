import json
from pathlib import Path

from config.settings import DATA_LABEL

DATASET_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "vehicles_sim_30.json"
)


def load_vehicles():
    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        return json.load(dataset_file)


def test_dataset_has_exactly_30_vehicles():
    assert len(load_vehicles()) == 30


def test_vehicle_ids_and_plates_are_unique():
    vehicles = load_vehicles()
    assert len({vehicle["plate_number"] for vehicle in vehicles}) == len(vehicles)
    assert len({vehicle["sim_id"] for vehicle in vehicles}) == len(vehicles)


def test_all_vehicles_are_labeled_as_simulated():
    assert all(vehicle["data_label"] == DATA_LABEL for vehicle in load_vehicles())


def test_categories_and_vehicle_types_are_valid():
    vehicles = load_vehicles()
    assert all(
        vehicle["category"] in {"SIVITAS", "TAMU"}
        and vehicle["vehicle_type"] in {"MOTOR", "MOBIL"}
        for vehicle in vehicles
    )
    assert {vehicle["category"] for vehicle in vehicles} == {"SIVITAS", "TAMU"}
    assert {vehicle["vehicle_type"] for vehicle in vehicles} == {"MOTOR", "MOBIL"}
