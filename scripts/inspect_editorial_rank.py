"""Inspect cached triage ranks in an isolated checkout without model calls."""

import argparse
import gzip
import hashlib
import io
import json
import os
import sys
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def inspect_rank(day, query):
    if not query.strip() or len(query) > 160:
        raise ValueError("Consulta inválida.")
    os.environ["EDITORIAL_DIAGNOSTIC_CACHE_ONLY"] = "1"
    import archive_semantic_rank
    import pregenerator as p
    from editorial_shortlist import rank_verified_candidates
    from editorial_steps import plan_headline_lots, refine_triage_priority

    identity = p.discovery_snapshot_identity(day, "pt", "arquivo-first")
    snapshot = Path("temp_pregen/editorial_discovery") / day.isoformat() / f"{day}-{identity}.json.gz"
    discovery_complete = False
    rows = []
    try:
        with gzip.open(snapshot, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
        if (isinstance(payload, dict) and payload.get("schema") == p.DISCOVERY_SNAPSHOT_SCHEMA
                and payload.get("completed") is True
                and payload.get("edition") == day.isoformat()
                and payload.get("identity") == identity and payload.get("lang") == "pt"
                and payload.get("mode") == "arquivo-first"
                and isinstance(payload.get("rows"), list)
                and all(isinstance(row, dict) for row in payload["rows"])):
            rows = payload["rows"]
            discovery_complete = True
    except (OSError, EOFError, ValueError, TypeError):
        pass
    if not discovery_complete:
        partial_dir = snapshot.parent
        seen = set()
        for partial_path in sorted(partial_dir.glob(f"{day}-*.partial-*.json.gz")):
            try:
                with gzip.open(partial_path, "rt", encoding="utf-8") as handle:
                    payload = json.load(handle)
                if (not isinstance(payload, dict) or payload.get("partial") is not True
                        or payload.get("completed") is not False
                        or payload.get("edition") != day.isoformat()
                        or payload.get("schema") != p.DISCOVERY_SNAPSHOT_SCHEMA
                        or not isinstance(payload.get("identity"), str)
                        or payload.get("lang") != "pt" or payload.get("mode") != "arquivo-first"
                        or not isinstance(payload.get("rows"), list)):
                    continue
                for row in payload["rows"]:
                    if not isinstance(row, dict):
                        continue
                    digest = hashlib.sha256(json.dumps(
                        row, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                    ).encode("utf-8")).hexdigest()
                    if digest not in seen:
                        seen.add(digest)
                        rows.append(row)
            except (OSError, EOFError, ValueError, TypeError):
                continue
        if not rows:
            raise FileNotFoundError("Não existe snapshot completo nem shards parciais válidos.")
    fresh, urls, titles, exact = [], set(), set(), set()
    for row in rows:
        published = p._source_publication_date_matches(row, day)
        title = str(row.get("title") or "").strip()
        if (not published or not title or title.lower().startswith(("http://", "https://"))
                or row.get("title_source") == "url" or row.get("title_from_url") is True):
            continue
        url = row.get("canonical_url") or p.canonical_article_url(row.get("url") or row.get("source_url"))
        key = p.exact_duplicate_key(row)
        title_key = (published, row.get("duplicate_key") or p._fold_search_token(title))
        if (not url or (published, url) in urls or title_key in titles
                or (key and (published, key) in exact)):
            continue
        urls.add((published, url))
        titles.add(title_key)
        if key:
            exact.add((published, key))
        fresh.append(row)

    def no_semantic_rebuild(*args, **kwargs):
        raise RuntimeError("A cache semântica não está disponível; não foi recalculada.")

    with patch.object(archive_semantic_rank, "annotate_candidates", no_semantic_rebuild):
        primary, reserve, prepared = plan_headline_lots(fresh, p._edition_profile(day, "pt"), day)
    if prepared and reserve:
        primary = list(primary) + list(reserve)

    def evaluate(batch):
        scored, deferred = p._triage_all_dated_candidates(batch, "pt", day, already_prepared=prepared)
        if deferred or len(scored) != len(batch):
            raise RuntimeError("A triagem em cache está incompleta.")
        return [{k: v for k, v in item.items() if k != "idx"} for item in scored]

    ranked, remaining = rank_verified_candidates(primary, evaluate, batch_size=24, per_batch=6,
                                                 limit=100, propagate_errors=True, global_order=True)
    ranked = refine_triage_priority(
        p.nvidia_pool, ranked + remaining, "pt", day, p._edition_profile(day, "pt"),
        evidence_fn=p._source_evidence_text,
    )
    needle = p._fold_search_token(query)
    matches = [{"rank": index + 1, "title": item.get("title"),
                "url": item.get("canonical_url") or item.get("url"),
                "source_date": item.get("source_published_at"), "triage_score": item.get("_triage_score"),
                "priority_score": item.get("_editorial_priority_score"),
                "local_score": (item.get("_local_editorial_rank") or {}).get("score"),
                "selected_for_deep_analysis": index < 100}
               for index, item in enumerate(ranked)
               if needle in p._fold_search_token(item.get("title"))]
    return {"total_ranked": len(ranked), "matches": matches, "provider_calls": 0,
            "discovery_complete": discovery_complete, "discovery_rows": len(rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", type=date.fromisoformat, required=True)
    parser.add_argument("--query", required=True)
    args = parser.parse_args()
    with redirect_stdout(io.StringIO()):
        result = inspect_rank(args.edition, args.query)
    print(json.dumps(result, ensure_ascii=False))
