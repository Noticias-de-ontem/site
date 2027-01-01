"""Verify a restored discovery snapshot without invoking any editorial model."""

import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.generate_editorial_day import can_reuse_discovery


def check_snapshot(root, day, identity, schema):
    state_path = root / "editorial_runs" / f"{day}.json"
    snapshot_path = (root / "temp_pregen" / "editorial_discovery" / str(day)
                     / f"{day}-{identity}.json.gz")
    if not snapshot_path.is_file():
        return {"valid": False, "canonical_status": "missing", "error": "FileNotFoundError"}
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
        return {"valid": valid, "canonical_status": "complete" if valid else "incomplete",
                "rows": len(snapshot.get("rows", [])) if valid else 0,
                "state_status": state.get("status"), "state_error": state.get("error"),
                "state_stage": state.get("stage")}
    except (OSError, EOFError, ValueError, TypeError, AttributeError) as exc:
        return {"valid": False, "canonical_status": "unreadable", "error": type(exc).__name__}


def check_partial_snapshot(root, day, identity, schema):
    """Recognize verified partial shards across discovery identity revisions.

    The identity is strict for completed snapshots because those claim full
    archive coverage. Partial shards are only a resumable pool of already
    date/title-verified rows; the discovery pass still runs to completion and
    validates every row again. Keeping compatible shards across an identity
    revision prevents an interrupted run from losing hours of useful work.
    """
    directory = root / "temp_pregen" / "editorial_discovery" / str(day)
    # A previous complete snapshot from another discovery identity is still a
    # useful pool of date/title-verified candidate rows. It cannot certify the
    # new identity's archive coverage, but the isolated runner can revalidate
    # these rows while it performs a fresh full scan.
    paths = sorted(directory.glob(f"{day}-*.json.gz"),
                   key=lambda path: path.stat().st_mtime_ns) if directory.is_dir() else []
    error = "FileNotFoundError"
    groups = {}
    unique_rows = set()
    reused_stale_complete = False
    rejected_snapshots = []
    for path in paths:
        try:
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                snapshot = json.load(handle)
            if not isinstance(snapshot, dict):
                error = "ValueError"
                continue
            resumable = (snapshot.get("partial") is True and snapshot.get("completed") is False)
            stale_complete = snapshot.get("completed") is True
            cached_schema = snapshot.get("schema")
            valid = ((resumable or stale_complete)
                     and type(cached_schema) is int and cached_schema <= schema
                     and snapshot.get("edition") == str(day)
                     and isinstance(snapshot.get("identity"), str)
                     and bool(snapshot.get("identity"))
                     and snapshot.get("lang") == "pt"
                     and snapshot.get("mode") == "arquivo-first"
                     and isinstance(snapshot.get("rows"), list)
                     and all(isinstance(row, dict) for row in snapshot["rows"]))
            if valid:
                reused_stale_complete = reused_stale_complete or stale_complete
                # Shards from multiple interrupted runs are intentionally
                # merged by the loader, so validation reports that same union.
                run_id = str(snapshot.get("run_id") or path.name)
                run_attempt = str(snapshot.get("run_attempt") or "1")
                key = (run_id, run_attempt)
                group = groups.setdefault(key, {"rows": 0, "files": 0,
                                                 "stop_reason": snapshot.get("stop_reason")})
                for row in snapshot["rows"]:
                    digest = hashlib.sha256(json.dumps(
                        row, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                    ).encode("utf-8")).hexdigest()
                    if digest not in unique_rows:
                        unique_rows.add(digest)
                        group["rows"] += 1
                group["files"] += 1
            else:
                error = "ValueError"
                rejected_snapshots.append({
                    "file": path.name,
                    "schema": snapshot.get("schema"),
                    "edition": snapshot.get("edition"),
                    "lang": snapshot.get("lang"),
                    "mode": snapshot.get("mode"),
                    "partial": snapshot.get("partial"),
                    "completed": snapshot.get("completed"),
                    "rows_type": type(snapshot.get("rows")).__name__,
                })
        except (OSError, EOFError, ValueError, TypeError, AttributeError) as exc:
            error = type(exc).__name__
    if groups:
        return {"valid": True, "completed": False,
                "rows": len(unique_rows),
                "files": sum(group["files"] for group in groups.values()),
                "run_groups": len(groups),
                "stop_reason": "stale_completed_snapshot" if reused_stale_complete else "partial_discovery"}
    result = {"valid": False, "completed": False, "rows": 0, "error": error}
    if rejected_snapshots:
        result["rejected_snapshots"] = rejected_snapshots[:5]
    return result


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
        if partial.get("valid"):
            print("O snapshot completo está ausente; os shards parciais foram preservados para retoma, "
                  "mas a pesquisa integral ainda tem de terminar.", file=sys.stderr)
        else:
            print("A pesquisa restaurada não pode ser reutilizada com segurança.", file=sys.stderr)
    return 0 if result["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
