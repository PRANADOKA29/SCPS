"""Initialize and seed the local SCPS simulation database."""

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import DB_PATH
from src.db import DatabaseManager


def main() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    DatabaseManager.init_db(str(DB_PATH))
    DatabaseManager.seed_vehicles_from_json(
        str(DB_PATH), str(PROJECT_ROOT / "data" / "vehicles_sim_30.json")
    )
    print(f"Initialized simulation database: {DB_PATH}")


if __name__ == "__main__":
    main()
