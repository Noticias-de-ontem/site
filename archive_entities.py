"""Local entity recognition. Only model weights are downloaded, never article text."""
import argparse
import json
import os
from pathlib import Path
from functools import lru_cache

MODEL = "Xenova/bert-base-multilingual-cased-ner-hrl"
REVISION = "263e82c06569c8c2ac46238a7ae5107598934234"
VERSION = f"{MODEL}@{REVISION}:1"


def model_dir(root):
    return Path(os.getenv("ARQUIVO_NER_DIR", Path(root) / "models" / "multilingual-ner"))


def fetch_weights(directory):
    from huggingface_hub import snapshot_download
    snapshot_download(MODEL, revision=REVISION, local_dir=directory, token=False,
                      allow_patterns=["onnx/model_quantized.onnx", "config.json", "tokenizer.json"])


def entities(text, offsets, tags):
    spans = []
    for (start, end), tag in zip(offsets, tags):
        if not end:
            continue
        if tag in ("O", "B-DATE", "I-DATE"):
            continue
        prefix, kind = tag.split("-", 1)
        if kind not in {"PER", "ORG", "LOC"}:
            continue
        if spans and kind == spans[-1][0] and (prefix == "I" or start == spans[-1][2]):
            gap = text[spans[-1][2]:start]
            if not gap.strip() or gap in ("-", "’", "'"):
                spans[-1][2] = end
                continue
        spans.append([kind, start, end])
    groups = {"PER": [], "ORG": [], "LOC": []}
    for kind, start, end in spans:
        name = text[start:end].strip(" -,.!?()\"'“”«»")
        if len(name) > 1 and name not in groups[kind]:
            groups[kind].append(name)
    return dict(people_candidates=groups["PER"], institution_candidates=groups["ORG"],
                location_candidates=groups["LOC"], entity_extractor=VERSION)


@lru_cache(maxsize=1)
def _load(directory):
    import onnxruntime as ort
    from tokenizers import Tokenizer
    tok = Tokenizer.from_file(str(directory / "tokenizer.json"))
    tok.enable_padding()
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, min(6, int(os.getenv("ARQUIVO_NER_THREADS", "3"))))
    net = ort.InferenceSession(str(directory / "onnx/model_quantized.onnx"),
                               sess_options=opts, providers=["CPUExecutionProvider"])
    labels = json.loads((directory / "config.json").read_text(encoding="utf-8"))["id2label"]
    return tok, net, labels


def enrich(items, directory):
    if not items:
        return
    import numpy as np
    tok, net, labels = _load(Path(directory))
    pending = sorted((a for a in items if a.get("entity_extractor") != VERSION),
                     key=lambda a: len(a["title"]) + len(a["summary"]))
    for i in range(0, len(pending), 8):
        batch = pending[i:i+8]
        texts = [f"{a['title']}. {a['summary']}" for a in batch]
        enc = tok.encode_batch(texts)
        feed = {"input_ids": np.array([a.ids for a in enc], np.int64),
                "attention_mask": np.array([a.attention_mask for a in enc], np.int64),
                "token_type_ids": np.array([a.type_ids for a in enc], np.int64)}
        if feed["input_ids"].shape[1] > 512:
            if len(batch) > 1:
                for a in batch:
                    enrich([a],directory)
            else:
                print("[Entidades] Texto demasiado longo para o modelo. Mantidas as pistas locais.")
            continue
        output = net.run(None, {k.name:feed[k.name] for k in net.get_inputs()})[0].argmax(axis=-1)
        for item, text, sample, seq in zip(batch, texts, enc, output):
            item.update(entities(text, sample.offsets, [labels[str(n)] for n in seq]))


def backfill(root, day=None):
    from archive_news_index import ArchiveNewsIndex, SCHEMA_VERSION
    index = ArchiveNewsIndex(Path(root) / "archive_news_metadata.sqlite")
    directory = model_dir(root)
    with index._connection() as db:
        keys = [r[0] for r in db.execute("""SELECT key FROM articles WHERE extractor=?
                    AND coalesce(json_extract(payload,'$.entity_extractor'),'')<>?
                    ORDER BY substr(source_published_at,6,5)=? DESC, source_published_at<>'' DESC""",
                    (SCHEMA_VERSION, VERSION, day or ""))]
    print(f"[Entidades] {len(keys)} páginas por analisar.", flush=True)
    total = 0
    for start in range(0,len(keys),96):
        subset = keys[start:start+96]
        params = ",".join("?" for _ in subset)
        with index._connection() as db:
            rows = db.execute(f"SELECT key,payload FROM articles WHERE key IN ({params}) AND extractor=?",
                              [*subset, SCHEMA_VERSION]).fetchall()
        items = [json.loads(row[1]) for row in rows]
        enrich(items, directory)
        with index._connection() as db:
            updates = [(json.dumps(item,ensure_ascii=False,separators=(",",":")), key, old)
                       for (key,old), item in zip(rows,items) if item.get("entity_extractor")==VERSION]
            changes = db.executemany("UPDATE articles SET payload=? WHERE key=? AND payload=?",updates)
            total += changes.rowcount
        if start % 480 == 0:
            print(f"[Entidades] {total}/{len(keys)} páginas.", flush=True)
    print(f"[Entidades] {total} atualizadas.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--prioritize",help="Começar pelo dia MM-DD")
    parser.add_argument("--download",action="store_true",help="Descarregar o modelo fixado")
    parser.add_argument("--download-only",action="store_true")
    args = parser.parse_args()
    if args.download or args.download_only:
        fetch_weights(model_dir(args.root))
    if not args.download_only:
        backfill(args.root,args.prioritize)
