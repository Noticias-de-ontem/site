"""Summarize an editorial result cache without exposing source records.

The diagnostic is intentionally aggregate-only. It hashes any cache identity
before counting it, and never writes titles, URLs, excerpts, prompts, or row
contents to the report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


def _digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _safe_model(value: Any) -> str:
    """Keep provider/model labels while preventing arbitrary long output."""
    text = str(value or "").strip()
    if not text or len(text) > 180 or any(char in text for char in "\r\n"):
        return "unknown"
    return text


def _cache_files(base: Path) -> list[tuple[str, Path]]:
    """Return stage cache files, excluding aggregate or temporary markers."""
    files: list[tuple[str, Path]] = []
    if not base.is_dir():
        return files
    for path in sorted(base.rglob("*.json")):
        relative = path.relative_to(base)
        parts = relative.parts
        # A decision cache has stage/hash/file nesting. This excludes metrics,
        # progress and unresolved markers stored directly under the edition.
        if len(parts) != 3 or parts[2] != path.name:
            continue
        stage, namespace, filename = parts
        if not stage or not namespace or filename.startswith("."):
            continue
        files.append((f"{stage}/{namespace}", path))
    return files


def _identity(row: dict[str, Any], path: Path) -> tuple[str, str]:
    explicit = row.get("_cache_identity")
    if isinstance(explicit, dict) and explicit:
        return _digest(explicit), "explicit"
    # Older cache rows omit the private identity. The filename is already a
    # digest and is safe to use as an opaque fallback fingerprint.
    return path.stem, "filename"


def summarize_cache(root: Path, target_date: str) -> dict[str, Any]:
    base = root / "temp_pregen" / "editorial_batches" / target_date
    namespace_counts: Counter[str] = Counter()
    stage_counts: Counter[str] = Counter()
    model_counts: Counter[str] = Counter()
    identity_counts: Counter[str] = Counter()
    identity_namespaces: defaultdict[str, set[str]] = defaultdict(set)
    identity_sources: Counter[str] = Counter()
    parse_errors = 0
    json_objects = 0
    decision_rows = 0
    files_seen = 0

    for namespace, path in _cache_files(base):
        files_seen += 1
        namespace_counts[namespace] += 1
        stage = namespace.split("/", 1)[0]
        stage_counts[stage] += 1
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError, TypeError):
            parse_errors += 1
            continue
        if not isinstance(payload, dict):
            continue
        json_objects += 1
        if not any(key in payload for key in ("_model", "score", "eligible", "verdict")):
            continue
        decision_rows += 1
        model = _safe_model(payload.get("_model"))
        model_counts[model] += 1
        fingerprint, source = _identity(payload, path)
        identity_counts[fingerprint] += 1
        identity_namespaces[fingerprint].add(namespace)
        identity_sources[source] += 1

    duplicate_fingerprints = {
        key for key, namespaces in identity_namespaces.items()
        if len(namespaces) > 1
    }
    duplicate_rows = sum(identity_counts[key] for key in duplicate_fingerprints)
    runtime_path = root / "temp_pregen" / "editorial_runtime" / f"{target_date}.json"
    runtime = {"present": runtime_path.is_file()}
    if runtime_path.is_file():
        try:
            runtime_payload = json.loads(runtime_path.read_text(encoding="utf-8"))
            events = runtime_payload.get("events", []) if isinstance(runtime_payload, dict) else []
            runtime["events"] = len(events) if isinstance(events, list) else 0
            runtime["provider_failures"] = sum(
                1 for event in events
                if isinstance(event, dict) and str(event.get("result", "")) != "ok"
            ) if isinstance(events, list) else 0
        except (OSError, UnicodeError, ValueError, TypeError):
            runtime["parse_error"] = True

    return {
        "target_date": target_date,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cache_root_present": base.is_dir(),
        "files_seen": files_seen,
        "json_objects": json_objects,
        "decision_rows": decision_rows,
        "parse_errors": parse_errors,
        "namespace_counts": dict(sorted(namespace_counts.items())),
        "stage_counts": dict(sorted(stage_counts.items())),
        "model_counts": dict(sorted(model_counts.items())),
        "identity_sources": dict(sorted(identity_sources.items())),
        "unique_source_identities": len(identity_counts),
        "duplicate_source_identities_across_namespaces": len(duplicate_fingerprints),
        "rows_in_duplicate_source_identities": duplicate_rows,
        "runtime": runtime,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-date", required=True)
    parser.add_argument("--root", type=Path,
                        default=Path(os.environ.get("EDITORIAL_CACHE_ROOT", ".")))
    parser.add_argument("--report", type=Path,
                        default=Path(os.environ.get("RUNNER_TEMP", ".")) / "editorial-cache-audit.json")
    args = parser.parse_args(argv)
    try:
        if date.fromisoformat(args.target_date).isoformat() != args.target_date:
            raise ValueError
    except ValueError:
        parser.error("--target-date must use YYYY-MM-DD")
    report = summarize_cache(args.root, args.target_date)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["cache_root_present"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
