"""Export the global CDXJ capture index as bounded, partitioned Parquet."""

import argparse
import os
from pathlib import Path
import shutil
import sqlite3

DEFAULT_DATASET = "MaNmAxImO/arquivo-pt-capture-index"
INDEX_NAME = "archive_capture_state.sqlite"


def _read_token():
    token = os.getenv("HF_TOKEN")
    if token:
        return token
    env_file = Path(".env")
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "HF_TOKEN":
                return value.strip().strip("\"'")
    raise RuntimeError("Define HF_TOKEN no ambiente, no .env local ou nos secrets do GitHub.")


def _complete(db_path):
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30) as db:
        total, complete = db.execute(
            "SELECT count(*),sum(complete) FROM source_files"
        ).fetchone()
        if not total or total != complete:
            raise RuntimeError(f"O inventário ainda está incompleto: {complete or 0}/{total or 0} ficheiros.")
        required = {"captures", "digest_representatives"}
        present = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if not required.issubset(present):
            raise RuntimeError("O índice de capturas não tem o esquema esperado.")
        return db.execute("""SELECT count(*),sum(processing_state='duplicate'),
            sum(processing_state='invalid') FROM captures""").fetchone()


def export_parquet(db_path, output_dir):
    import duckdb

    db_path = Path(db_path).resolve()
    if db_path.is_dir():
        db_path = db_path / INDEX_NAME
    if not db_path.is_file():
        raise FileNotFoundError(db_path)
    counts = _complete(db_path)
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "captures").mkdir(exist_ok=True)
    (output_dir / "digest_representatives").mkdir(exist_ok=True)
    (output_dir / "manifests").mkdir(exist_ok=True)
    with duckdb.connect(":memory:") as con:
        con.execute("SET memory_limit='128MB'")
        con.execute("SET threads=1")
        con.execute("INSTALL sqlite")
        con.execute("LOAD sqlite")
        escaped_path = str(db_path).replace("'", "''")
        con.execute(f"ATTACH '{escaped_path}' AS capture_db (TYPE sqlite, READ_ONLY)")
        con.execute("""COPY (
            SELECT source_file, byte_offset, captured_at, url, digest, mime,
                   processing_state AS digest_state,
                   CASE processing_state
                     WHEN 'duplicate' THEN 'duplicate'
                     WHEN 'invalid' THEN 'invalid'
                     ELSE 'pending'
                   END AS page_state,
                   CASE WHEN source_file GLOB '[0-9][0-9][0-9][0-9]/*'
                     THEN substr(source_file,1,4) ELSE 'unknown' END AS source_year,
                   CASE WHEN source_file GLOB '[0-9][0-9][0-9][0-9]/*'
                     THEN replace(substr(source_file,6),'.cdxj','') ELSE 'unknown' END AS source_day
            FROM capture_db.main.captures
        ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD,
                PARTITION_BY (source_year, source_day))""", [str(output_dir / "captures")])
        con.execute("""COPY (
            SELECT digest, source_file, byte_offset, captured_at, url, mime,
                   substr(digest,1,2) AS prefix
            FROM capture_db.main.digest_representatives
        ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD,
                PARTITION_BY (prefix))""", [str(output_dir / "digest_representatives")])
        con.execute("""COPY (
            SELECT path AS source_file, size, mtime_ns, next_offset, records,
                   digests, duplicates, invalid, complete
            FROM capture_db.main.source_files
        ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""", [str(output_dir / "manifests" / "source_files.parquet")])
    print(f"[Export] Capturas: {counts[0]}; repetidas: {counts[1] or 0}; inválidas: {counts[2] or 0}.", flush=True)
    return output_dir


def publish(output_dir, dataset=DEFAULT_DATASET):
    from huggingface_hub import HfApi

    output_dir = Path(output_dir).resolve()
    card = Path(__file__).parent / "docs" / "HF_CAPTURE_INDEX_CARD.md"
    if not card.is_file():
        raise FileNotFoundError(card)
    shutil.copyfile(card, output_dir / "README.md")
    token = _read_token()
    api = HfApi(token=token)
    api.create_repo(repo_id=dataset, repo_type="dataset", private=False, exist_ok=True)
    api.upload_large_folder(
        repo_id=dataset,
        repo_type="dataset",
        folder_path=str(output_dir),
        num_workers=2,
        commit_message="Publish global CDXJ capture and digest index",
    )
    print(f"[Hugging Face] Índice público publicado em {dataset}.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(r"D:\arquivo_cdxj"))
    parser.add_argument("--output", type=Path, default=Path(r"D:\arquivo_cdxj\capture_index_export"))
    parser.add_argument("--dataset", default=DEFAULT_DATASET)
    parser.add_argument("--upload", action="store_true", help="Publicar o dataset no Hugging Face.")
    args = parser.parse_args()
    output = export_parquet(args.db, args.output)
    if args.upload:
        publish(output, args.dataset)


if __name__ == "__main__":
    main()
