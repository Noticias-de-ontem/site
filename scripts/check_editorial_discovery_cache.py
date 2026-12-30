"""Verify a restored discovery snapshot without invoking any editorial model."""

import argparse
import gzip
import json
import sys
from datetime import date
from pathlib import Path
from collections import Counter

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


def check_partial_snapshot(root, day, identity, schema):
    """Recognize the newest run's partial shards without treating them as complete."""
    directory = root / "temp_pregen" / "editorial_discovery" / str(day)
    paths = sorted(directory.glob(f"{day}-{identity}.partial-*.json.gz"),
                   key=lambda path: path.stat().st_mtime_ns) if directory.is_dir() else []
    error = "FileNotFoundError"
    groups = {}
    for path in paths:
        try:
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                snapshot = json.load(handle)
            valid = (isinstance(snapshot, dict) and snapshot.get("partial") is True
                     and snapshot.get("completed") is False
                     and snapshot.get("schema") == schema
                     and snapshot.get("edition") == str(day)
                     and snapshot.get("identity") == identity
                     and snapshot.get("lang") == "pt"
                     and snapshot.get("mode") == "arquivo-first"
                     and isinstance(snapshot.get("rows"), list)
                     and all(isinstance(row, dict) for row in snapshot["rows"]))
            if valid:
                # Shards share one run/attempt identity. Older single-file
                # partial checkpoints remain valid as a one-file group.
                run_id = str(snapshot.get("run_id") or path.name)
                run_attempt = str(snapshot.get("run_attempt") or "1")
                key = (run_id, run_attempt)
                group = groups.setdefault(key, {"rows": 0, "files": 0, "mtime": 0,
                                                 "stop_reason": snapshot.get("stop_reason")})
                group["rows"] += len(snapshot["rows"])
                group["files"] += 1
                group["mtime"] = max(group["mtime"], path.stat().st_mtime_ns)
            else:
                error = "ValueError"
        except (OSError, EOFError, ValueError, TypeError, AttributeError) as exc:
            error = type(exc).__name__
    if groups:
        group = max(groups.values(), key=lambda value: value["mtime"])
        return {"valid": True, "completed": False, "rows": group["rows"],
                "files": group["files"], "stop_reason": group["stop_reason"]}
    return {"valid": False, "completed": False, "rows": 0, "error": error}


def cache_artifact_counts(root, day):
    """Count cached rationale fields needing repair without invoking a model."""
    from editorial_copy_rules import has_editorial_metadata_artifact
    counts = Counter()
    base = root / "temp_pregen" / "editorial_batches" / str(day)
    for stage in ("analysis", "audit", "audit_single", "audit_reconsider", "audit_reconsider_single"):
        for path in (base / stage).glob("*/*.json"):
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(row, dict):
                    continue
                if stage == "analysis":
                    relevance = row.get("relevance") or {}
                    bad = row.get("eligible") is True and has_editorial_metadata_artifact(
                        relevance.get("justification") or relevance.get("justificacao"))
                else:
                    bad = row.get("verdict") == "accept" and has_editorial_metadata_artifact(row.get("reason"))
                counts[f"{stage}_total"] += 1
                if bad:
                    counts[f"{stage}_corrupted"] += 1
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date", type=date.fromisoformat)
    day = parser.parse_args().date
    from pregenerator import DISCOVERY_SNAPSHOT_SCHEMA, discovery_snapshot_identity
    identity = discovery_snapshot_identity(day, "pt", "arquivo-first")
    result = check_snapshot(Path.cwd(), day, identity, DISCOVERY_SNAPSHOT_SCHEMA)
    partial = check_partial_snapshot(Path.cwd(), day, identity, DISCOVERY_SNAPSHOT_SCHEMA)
    print(json.dumps({"date": str(day), **result, "partial_snapshot": partial,
                      "cache_artifacts": cache_artifact_counts(Path.cwd(), day)},
                     ensure_ascii=False))
    if not result["valid"]:
        print("A pesquisa restaurada não pode ser reutilizada com segurança.", file=sys.stderr)
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
