"""Compare local ranking with and without stored semantic vectors on seven editions."""

import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from editorial_steps import _local_editorial_scores, _words


def main():
    import numpy as np
    from archive_semantic_index import _encode, _open_encoder, MODEL_VERSION

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--start", default="2026-12-05")
    parser.add_argument("--profile", default="Interesse público em Portugal, impacto concreto e relevância histórica")
    parser.add_argument("--posts", default="pending_posts.json")
    parser.add_argument("--sample", type=int, default=128)
    parser.add_argument("--encode-missing", action="store_true")
    args = parser.parse_args()
    root = Path(args.root)
    tokenizer, session = _open_encoder(root, threads=1)
    posts = json.loads(Path(args.posts).read_text(encoding="utf-8"))
    db = sqlite3.connect((root / "archive_news_metadata.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    report = []
    try:
        for offset in range(7):
            edition = date.fromisoformat(args.start) + timedelta(days=offset)
            query = _encode(tokenizer, session, [f"query: {args.profile}. Edição {edition}"])[0].astype(np.float32) / 127
            rows = db.execute("""SELECT a.payload,e.vector FROM articles a LEFT JOIN article_embeddings e
                ON e.article_key=a.key AND e.model_version=? WHERE substr(a.source_published_at,6,5)=?
                AND substr(a.source_published_at,1,4)<? AND a.date_evidence<>'' ORDER BY a.key LIMIT ?""",
                (MODEL_VERSION, edition.strftime("%m-%d"), str(edition.year), max(10, min(500, args.sample)))).fetchall()
            articles = []
            for raw, vector in rows:
                item = json.loads(raw)
                if vector:
                    v = np.frombuffer(vector, dtype=np.int8).astype(np.float32) / 127
                    if v.shape == query.shape:
                        item["_semantic_similarity"] = float(v @ query)
                articles.append(item)
            if args.encode_missing:
                from archive_semantic_index import _input_text
                missing = [a for a in articles if "_semantic_similarity" not in a]
                for start in range(0, len(missing), 8):
                    batch = missing[start:start + 8]
                    vectors = _encode(tokenizer, session, [_input_text(a) for a in batch]).astype(np.float32) / 127
                    for article, vector in zip(batch, vectors):
                        article["_semantic_similarity"] = float(vector @ query)
            counts = Counter(w for a in articles for w in set(_words(a.get("title"))))
            baseline, semantic = [], []
            for item in articles:
                plain = dict(item)
                plain.pop("_semantic_similarity", None)
                baseline.append((_local_editorial_scores(plain, counts, len(articles), ())['score'], item))
                semantic.append((_local_editorial_scores(item, counts, len(articles), ())['score'], item))
            def top(rows):
                chosen = set()
                for _, a in sorted(rows, key=lambda x: -x[0]):
                    chosen.add(str(a.get("canonical_url") or a.get("source_url") or a.get("url") or a.get("title")))
                    if len(chosen) == 10:
                        break
                return chosen
            confirmed = sum(1 for p in posts if isinstance(p, dict) and p.get("date") == edition.isoformat()
                            and p.get("human_choice_confirmed") is True and p.get("approval_source") != "automatic"
                            and p.get("lang", "pt") == "pt")
            report.append({"edition": str(edition), "articles": len(articles),
                           "with_vectors": sum("_semantic_similarity" in a for a in articles),
                           "top10_overlap": len(top(baseline) & top(semantic)), "confirmed_choices": confirmed})
    finally:
        db.close()
    print(json.dumps({"days": report, "note": "Overlap is not an editorial quality score."}, indent=2))


if __name__ == "__main__":
    main()
