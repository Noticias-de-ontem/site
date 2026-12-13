---
task_categories:
  - text-retrieval
language:
  - pt
  - en
pretty_name: Arquivo.pt verified news metadata and semantic index
---

# Arquivo.pt verified news metadata and semantic index

This public dataset contains metadata extracted from news pages preserved by [Arquivo.pt](https://arquivo.pt/) for the Notícias de Ontem project and its Arquivo.pt Award submission.

It is a working index for retrieval and research. It does not contain the raw CDXJ collections, complete article bodies, or photographs. Rows are partitioned by original publication calendar day and year in `articles/calendar_day=MM-DD/year=YYYY.parquet`.

## Fields

- `article_key`: stable identifier for an archived capture.
- `canonical_url`, `url`, `source_url`: normalized and original source references.
- `archive_capture_at`: timestamp of the archived capture.
- `source_published_at`: publication date confirmed from the archived page.
- `date_evidence`: evidence class used to confirm that date.
- `title`, `summary`, `global_context`: extracted headline and concise textual metadata.
- `source_profile`, `content_mode`, `topic_terms`, `people_candidates`, `institution_candidates`: descriptive retrieval metadata.
- `duplicate_key`: normalized headline duplicate hint, not a relevance score.
- `embedding`: optional 384-dimensional quantized Multilingual E5 Small vector, stored as 384 signed 8-bit values.
- `model_version`, `input_fingerprint`, `embedding_updated_at`: reproducibility metadata for the optional vector.

Embeddings represent textual similarity only. They are not editorial scores. Editorial relevance is re-evaluated for each target edition and may change with current context.

Source pages remain the property of their respective publishers. This dataset provides references and limited metadata for archival discovery. Users should consult the linked source and Arquivo.pt capture for the original material.
