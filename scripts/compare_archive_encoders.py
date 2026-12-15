"""Compare E5 and multilingual MiniLM on bounded samples of verified articles.

The retrieval metric measures recovery of an article from a shortened query.
It does not measure editorial preference or historical factual accuracy.
"""

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from archive_semantic_index import _encode, _open_encoder

MINILM = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"


def open_minilm(root, download):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    directory = Path(root) / "models" / "multilingual-minilm"
    if download:
        from huggingface_hub import snapshot_download
        snapshot_download(MINILM, revision=REVISION, local_dir=str(directory), token=False,
                          allow_patterns=["onnx/model_quint8_avx2.onnx", "tokenizer.json"])
    tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=256)
    tokenizer.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(directory / "onnx" / "model_quint8_avx2.onnx"),
                                   sess_options=options, providers=["CPUExecutionProvider"])
    return tokenizer, session


def evaluate(encoder, articles, e5):
    import numpy as np

    tokenizer, session = encoder
    passages = [f"{a['title']}. {str(a.get('summary') or '')[:400]}" for a in articles]
    queries = [" ".join(str(a["title"]).split()[:8]) for a in articles]
    if e5:
        passages = ["passage: " + p for p in passages]
        queries = ["query: " + q for q in queries]
    started = time.monotonic()
    def encode(texts):
        return np.concatenate([_encode(tokenizer, session, texts[i:i + 8]).astype(np.float32) / 127.0
                               for i in range(0, len(texts), 8)])
    p, q = encode(passages), encode(queries)
    scores = q @ p.T
    ranks = [int(np.where(np.argsort(-row) == i)[0][0]) + 1 for i, row in enumerate(scores)]
    return {"seconds": round(time.monotonic() - started, 2), "recall_at_5": round(sum(r <= 5 for r in ranks) / len(ranks), 4),
            "mean_reciprocal_rank": round(sum(1 / r for r in ranks) / len(ranks), 4)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--sample", type=int, default=128)
    parser.add_argument("--download-minilm", action="store_true")
    args = parser.parse_args()
    root = Path(args.root)
    with sqlite3.connect((root / "archive_news_metadata.sqlite").resolve().as_uri() + "?mode=ro", uri=True) as db:
        rows = db.execute("SELECT payload FROM articles WHERE source_published_at<>'' AND date_evidence<>'' ORDER BY key LIMIT ?",
                          (max(2, min(500, args.sample)),)).fetchall()
    articles = [a for (raw,) in rows if (a := json.loads(raw)).get("title")]
    if len(articles) < 2:
        raise ValueError("Not enough verified articles.")
    print(json.dumps({"articles": len(articles), "e5": evaluate(_open_encoder(root), articles, True),
                      "minilm": evaluate(open_minilm(root, args.download_minilm), articles, False)}, indent=2))


if __name__ == "__main__":
    main()
