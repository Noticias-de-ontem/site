"""Verify a restored discovery snapshot without invoking any editorial model."""

import argparse
import gzip
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.generate_editorial_day import can_reuse_discovery


def check_snapshot(root, day, identity, schema):
    state_path = root / "editorial_runs" / f"{day}.json"
    snapshot_path = (root / "temp_pregen" / "editorial_discovery" / str(day)
                     / f"{day}-{identity}.json.gz")
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        with gzip.open(snapshot_path, "rt", encoding="utf-8") as handle:
            snapshot = json.load(handle)
        valid = (isinstance(state, dict) and can_reuse_discovery(state, day)
                 and isinstance(snapshot, dict) and snapshot.get("completed") is True
                 and snapshot.get("schema") == schema
                 and snapshot.get("edition") == str(day) and snapshot.get("identity") == identity
                 and snapshot.get("lang") == "pt" and snapshot.get("mode") == "arquivo-first"
                 and isinstance(snapshot.get("rows"), list)
                 and all(isinstance(row, dict) for row in snapshot["rows"]))
        return {"valid": valid, "rows": len(snapshot.get("rows", [])) if valid else 0,
                "state_status": state.get("status"), "state_error": state.get("error"),
                "state_stage": state.get("stage")}
    except (OSError, EOFError, ValueError, TypeError, AttributeError) as exc:
        return {"valid": False, "error": type(exc).__name__}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", type=date.fromisoformat)
    day = parser.parse_args().date
    from pregenerator import DISCOVERY_SNAPSHOT_SCHEMA, discovery_snapshot_identity
    identity = discovery_snapshot_identity(day, "pt", "arquivo-first")
    result = check_snapshot(Path.cwd(), day, identity, DISCOVERY_SNAPSHOT_SCHEMA)
    print(json.dumps({"date": str(day), **result}, ensure_ascii=False))
    if not result["valid"]:
        print("A pesquisa restaurada não pode ser reutilizada com segurança.", file=sys.stderr)
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
