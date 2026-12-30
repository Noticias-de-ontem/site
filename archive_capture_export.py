"""Export the global CDXJ capture index as bounded, partitioned Parquet."""

import argparse
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone

DEFAULT_DATASET = "MaNmAxImO/arquivo-pt-capture-index"
INDEX_NAME = "archive_capture_state.sqlite"


def manifest_sha256(manifest):
    """Hash the manifest payload independently of its self-referential digest."""
    payload = dict(manifest or {})
    payload.pop("manifest_sha256", None)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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


def _complete(db_path, *, require_complete=True):
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)) as db:
        total, complete = db.execute(
            "SELECT count(*),sum(complete) FROM source_files"
        ).fetchone()
        if not total:
            raise RuntimeError("O índice de capturas não tem ficheiros de origem.")
        if require_complete and total != complete:
            raise RuntimeError(f"O inventário ainda está incompleto: {complete or 0}/{total or 0} ficheiros.")
        required = {"captures", "digest_representatives"}
        present = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if not required.issubset(present):
            raise RuntimeError("O índice de capturas não tem o esquema esperado.")
        source_rows = {
            row[0]: row[1:]
            for row in db.execute("""SELECT path,size,records,digests,duplicates,invalid,complete
                FROM source_files""")
        }
        expected_records = expected_digests = 0
        if require_complete:
            inventory_path = Path(db_path).parent / "archive_inventory.sqlite"
            if not inventory_path.is_file():
                raise RuntimeError(f"Inventário original não encontrado: {inventory_path}")
            with closing(sqlite3.connect(f"file:{inventory_path}?mode=ro", uri=True, timeout=30)) as inventory:
                inventory_rows = inventory.execute("SELECT path,size,counts FROM inventory")
                inventory_count = 0
                for path, size, counts_json in inventory_rows:
                    inventory_count += 1
                    state = source_rows.get(path)
                    if state is None:
                        raise RuntimeError(f"Ficheiro do inventário ausente no índice: {path}")
                    if state[0] != size or state[5] != 1:
                        raise RuntimeError(f"Tamanho ou estado divergente para {path}.")
                    counts = json.loads(counts_json or "{}")
                    records = int(counts.get("records", 0))
                    digests = int(counts.get("digest", 0))
                    if (state[1], state[2]) != (records, digests):
                        raise RuntimeError(
                            f"Contagem divergente para {path}: índice={state[1]}/{state[2]}, "
                            f"inventário={records}/{digests}."
                        )
                    expected_records += records
                    expected_digests += digests
            if inventory_count != len(source_rows):
                raise RuntimeError(
                    f"Número de ficheiros divergente: índice={len(source_rows)}, inventário={inventory_count}."
                )
        else:
            # A bounded run may publish the checkpoint it has already scanned.
            # Validate every persisted row so a partial export can never hide a
            # duplicate offset or a row belonging to an unknown source file.
            orphan = db.execute(
                "SELECT count(*) FROM captures c LEFT JOIN source_files s "
                "ON s.path=c.source_file WHERE s.path IS NULL"
            ).fetchone()[0]
            if orphan:
                raise RuntimeError(f"O índice contém {orphan} capturas sem ficheiro de origem.")
            mismatch = db.execute(
                "SELECT s.path FROM source_files s LEFT JOIN captures c "
                "ON c.source_file=s.path GROUP BY s.path,s.records "
                "HAVING count(c.source_file) <> s.records LIMIT 1"
            ).fetchone()
            if mismatch:
                raise RuntimeError(f"Contagem parcial inconsistente para {mismatch[0]}.")

        capture_count, digest_count, duplicate_count, invalid_count = db.execute("""SELECT
            count(*),sum(digest<>''),sum(processing_state='duplicate'),
            sum(processing_state='invalid') FROM captures""").fetchone()
        _records, _digests, source_duplicates, source_invalid = db.execute("""SELECT
            sum(records),sum(digests),sum(duplicates),sum(invalid) FROM source_files""").fetchone()
        representative_count = db.execute(
            "SELECT count(*) FROM digest_representatives"
        ).fetchone()[0]
        unique_digest_count = db.execute(
            "SELECT count(DISTINCT digest) FROM captures WHERE digest<>''"
        ).fetchone()[0]
        checks = {
            "duplicados vs ficheiros": (duplicate_count or 0, source_duplicates or 0),
            "inválidos vs ficheiros": (invalid_count or 0, source_invalid or 0),
            # Invalid captures can still carry a digest. Repeated invalid
            # captures remain in the archive and are marked invalid, so they
            # are not included in the duplicate counter. Compare the summary
            # table with the actual number of distinct non-empty digests.
            "representantes de digest": (representative_count, unique_digest_count),
        }
        if require_complete:
            checks.update({
                "capturas vs ficheiros": (capture_count, expected_records),
                "digest vs inventário": (digest_count or 0, expected_digests),
                "digest vs ficheiros": (_digests or 0, expected_digests),
            })
        else:
            checks.update({
                "capturas vs estado": (capture_count, _records or 0),
                "digest vs estado": (digest_count or 0, _digests or 0),
            })
        for label, (actual, expected) in checks.items():
            if actual != expected:
                raise RuntimeError(f"Validação falhou ({label}): índice={actual}, esperado={expected}.")
        return capture_count, duplicate_count or 0, invalid_count or 0


def export_publication_hints(con, output_dir):
    """Export cross-day URL hints from an attached read-only capture database."""
    output_dir = Path(output_dir)
    (output_dir / "publication_hints").mkdir(parents=True, exist_ok=True)
    # DuckDB can produce many small files per partition while streaming a large
    # table. Compact them before upload so a daily reader needs only one file.
    with tempfile.TemporaryDirectory(prefix="publication-hints-", dir=output_dir.parent) as temp:
        staged = Path(temp) / "partitions"
        con.execute("""COPY (
        WITH capture_rows AS (
            SELECT source_file, byte_offset, captured_at, url, digest, mime,
                   CASE WHEN source_file GLOB '[0-9][0-9][0-9][0-9]/*'
                     THEN replace(substr(source_file,6),'.cdxj','') ELSE '' END AS source_day,
                   regexp_extract(url, '^https?://[^/?#]+([^?#]*)', 1) AS url_path
            FROM capture_db.main.captures
        ), dated AS (
            SELECT source_file, byte_offset, captured_at, url, digest, mime, source_day,
                   try_strptime(
                     regexp_extract(url_path, '/((?:19|20)[0-9]{2})[-_/]([0-9]{1,2})[-_/]([0-9]{1,2})(?:[-_/.?#]|$)', 1)
                     || '-' || lpad(regexp_extract(url_path, '/((?:19|20)[0-9]{2})[-_/]([0-9]{1,2})[-_/]([0-9]{1,2})(?:[-_/.?#]|$)', 2), 2, '0')
                     || '-' || lpad(regexp_extract(url_path, '/((?:19|20)[0-9]{2})[-_/]([0-9]{1,2})[-_/]([0-9]{1,2})(?:[-_/.?#]|$)', 3), 2, '0'),
                     '%Y-%m-%d'
                   ) AS hinted_date
            FROM capture_rows
        )
        SELECT url, captured_at, digest, mime, source_file, byte_offset,
               strftime(hinted_date, '%Y') AS route_year,
               strftime(hinted_date, '%m-%d') AS route_day
        FROM dated
        WHERE hinted_date IS NOT NULL
          AND (source_day = '' OR strftime(hinted_date, '%m-%d') <> source_day)
        ) TO ? (FORMAT PARQUET, COMPRESSION ZSTD,
                PARTITION_BY (route_day))""", [str(staged)])
        if not staged.exists():
            return
        for partition in sorted(staged.iterdir()):
            if not partition.is_dir() or not partition.name.startswith("route_day="):
                continue
            destination = output_dir / "publication_hints" / partition.name / "data.parquet"
            destination.parent.mkdir(parents=True, exist_ok=True)
            pattern = (partition / "*.parquet").as_posix().replace("'", "''")
            target = destination.as_posix().replace("'", "''")
            con.execute(f"COPY (SELECT * FROM read_parquet('{pattern}', hive_partitioning=false)) "
                        f"TO '{target}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000)")


def export_parquet(db_path, output_dir, *, allow_incomplete=False):
    import duckdb

    db_path = Path(db_path).resolve()
    if db_path.is_dir():
        db_path = db_path / INDEX_NAME
    if not db_path.is_file():
        raise FileNotFoundError(db_path)
    counts = _complete(db_path, require_complete=not allow_incomplete)
    with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)) as db:
        source_file_count, complete_file_count = db.execute(
            "SELECT count(*),sum(complete) FROM source_files"
        ).fetchone()
    # A bounded checkpoint can contain only complete rows while still omitting
    # source files from the global inventory. Keep it explicitly partial; only
    # a strict export is allowed to certify complete inventory coverage.
    coverage_complete = bool(
        not allow_incomplete
        and source_file_count
        and source_file_count == (complete_file_count or 0)
    )
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "captures").mkdir(exist_ok=True)
    (output_dir / "publication_hints").mkdir(exist_ok=True)
    (output_dir / "digest_representatives").mkdir(exist_ok=True)
    (output_dir / "manifests").mkdir(exist_ok=True)
    duckdb_temp = output_dir.parent / "duckdb_temp"
    duckdb_temp.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(":memory:") as con:
        con.execute("SET memory_limit='512MB'")
        escaped_temp_dir = str(duckdb_temp).replace("\\", "/").replace("'", "''")
        con.execute(f"SET temp_directory='{escaped_temp_dir}'")
        con.execute("SET threads=1")
        con.execute("SET preserve_insertion_order=false")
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
                PARTITION_BY (source_day))""", [str(output_dir / "captures")])
        # A URL date is only a retrieval hint.  Partitioning these pointers by
        # that hint lets the daily reader inspect captures made on a different
        # CDXJ day without downloading all 366 capture-day partitions.  The
        # page is still fetched and its publication date is independently
        # verified before it can enter the factual news index.
        export_publication_hints(con, output_dir)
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
    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    manifest = {
        "schema_version": 1,
        "generated_at": generated_at,
        # A caller can pin this to the source export commit.  The timestamp
        # fallback still makes every newly published snapshot distinct.
        "manifest_revision": (os.environ.get("ARQUIVO_CAPTURE_MANIFEST_REVISION", "").strip()
                               or generated_at),
        "complete": coverage_complete,
        "source_files": source_file_count,
        "complete_source_files": complete_file_count or 0,
        "captures": counts[0],
        "duplicates": counts[1] or 0,
        "invalid": counts[2] or 0,
        "publication_hints": {
            "partition": "route_day",
            "columns": ["url", "captured_at", "digest", "mime", "source_file", "byte_offset", "route_year", "route_day"],
            "description": "Datas de URL são apenas pistas de recuperação. A data de publicação exige validação da página recuperada.",
        },
        "description": "Índice de todas as capturas processadas até este checkpoint; complete indica cobertura integral dos ficheiros disponíveis.",
    }
    manifest["manifest_sha256"] = manifest_sha256(manifest)
    # Keep the completeness declaration next to the public partitions. A
    # resumed workflow can therefore publish a bounded checkpoint without
    # presenting it as the final inventory.
    (output_dir / "index_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"[Export] Capturas: {counts[0]}; repetidas: {counts[1] or 0}; inválidas: {counts[2] or 0}; "
          f"cobertura integral: {'sim' if coverage_complete else 'não'}.", flush=True)
    return output_dir


def manifest_regresses(local_manifest, remote_manifest):
    """Return whether an upload would replace a more complete checkpoint."""
    if not isinstance(remote_manifest, dict):
        return False
    if remote_manifest.get("complete") is True and (local_manifest or {}).get("complete") is not True:
        return True
    for field in ("source_files", "complete_source_files", "captures"):
        try:
            local_value = int((local_manifest or {}).get(field, 0) or 0)
            remote_value = int(remote_manifest.get(field, 0) or 0)
        except (TypeError, ValueError):
            return True
        if local_value < remote_value:
            return True
    return False


def _remote_manifest(dataset, token):
    from huggingface_hub import hf_hub_download

    try:
        path = hf_hub_download(
            repo_id=dataset,
            repo_type="dataset",
            filename="index_manifest.json",
            token=token,
        )
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status == 404 or exc.__class__.__name__ in {"EntryNotFoundError", "RepositoryNotFoundError"}:
            return None
        raise RuntimeError(f"Não foi possível validar o manifesto remoto antes da publicação: {exc}") from exc
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Manifesto remoto inválido: {exc}") from exc


def prepare_append_only_export(output_dir, stage_dir):
    """Stage content-addressed partitions without replacing legacy HF files."""
    output_dir, stage_dir = Path(output_dir), Path(stage_dir)
    manifest = json.loads((output_dir / "index_manifest.json").read_text(encoding="utf-8"))

    def stage_file(source, relative):
        target = stage_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            return
        try:
            os.link(source, target)
        except OSError:
            shutil.copyfile(source, target)

    def file_hash(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    for folder in ("captures", "digest_representatives", "publication_hints"):
        for source in sorted((output_dir / folder).rglob("*.parquet")):
            relative = source.relative_to(output_dir)
            stage_file(source, relative.parent / ("part-" + file_hash(source) + ".parquet"))
    source_files = output_dir / "manifests" / "source_files.parquet"
    if source_files.is_file():
        relative = Path("manifests") / "checkpoints" / (file_hash(source_files) + ".parquet")
        stage_file(source_files, relative)
        manifest["source_files_manifest"] = relative.as_posix()
    manifest["publication_mode"] = "append_only"
    stage_dir.mkdir(parents=True, exist_ok=True)
    (stage_dir / "index_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def publish(output_dir, dataset=DEFAULT_DATASET):
    from huggingface_hub import HfApi

    output_dir = Path(output_dir).resolve()
    card = Path(__file__).parent / "docs" / "HF_CAPTURE_INDEX_CARD.md"
    if not card.is_file():
        raise FileNotFoundError(card)
    token = _read_token()
    manifest_path = output_dir / "index_manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError("O export não tem index_manifest.json; publicação interrompida para proteger o dataset.")
    local_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    remote_manifest = _remote_manifest(dataset, token)
    if manifest_regresses(local_manifest, remote_manifest):
        raise RuntimeError(
            "O checkpoint local é menor do que o manifesto já publicado; "
            "a publicação foi interrompida para evitar perda de partições."
        )
    api = HfApi(token=token)
    api.create_repo(repo_id=dataset, repo_type="dataset", private=False, exist_ok=True)
    # Existing datasets can predate the manifest. Legacy data_0.parquet names
    # must never be overwritten by a partial checkpoint with different rows.
    with tempfile.TemporaryDirectory(prefix="capture-upload-", dir=output_dir.parent) as temp:
        stage = Path(temp)
        prepare_append_only_export(output_dir, stage)
        shutil.copyfile(card, stage / "README.md")
        api.upload_folder(repo_id=dataset, repo_type="dataset", folder_path=str(stage))
    print(f"[Hugging Face] Índice público publicado em {dataset}.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(r"D:\arquivo_cdxj"))
    parser.add_argument("--output", type=Path, default=Path(r"D:\arquivo_cdxj\capture_index_export"))
    parser.add_argument("--dataset", default=DEFAULT_DATASET)
    parser.add_argument("--upload", action="store_true", help="Publicar o dataset no Hugging Face.")
    parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="Exportar o checkpoint já processado e declarar a cobertura incompleta no manifesto.",
    )
    args = parser.parse_args()
    output = export_parquet(args.db, args.output, allow_incomplete=args.allow_incomplete)
    if args.upload:
        publish(output, args.dataset)


if __name__ == "__main__":
    main()
