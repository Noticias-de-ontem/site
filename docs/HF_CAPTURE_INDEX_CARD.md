---
license: other
language:
  - pt
task_categories:
  - text-retrieval
pretty_name: Arquivo.pt CDXJ capture index
---

# Arquivo.pt CDXJ capture index

This public dataset contains a derived index of capture metadata from locally
available Arquivo.pt CDXJ files. It preserves each source file and byte offset
so that a capture can be located in the original archive export without
republishing the CDXJ records themselves.

## Contents

- `captures/source_day=MM-DD/*.parquet`: one capture row with its source year,
  source file, byte offset, capture timestamp, URL, digest, MIME type, digest
  state, and page-processing state. The year remains a column for filtering.
- `digest_representatives/prefix=.../*.parquet`: one representative capture
  per distinct non-empty CDXJ content digest in each checkpoint. Readers
  deduplicate digests across immutable checkpoints.
- `publication_hints/route_day=MM-DD/*.parquet`: URL date hints for captures
  filed under a different day. These hints require independent page-date verification.
- `manifests/checkpoints/*.parquet`: immutable source-file inventories referenced
  by `index_manifest.json` when the export uses append-only publication.

New capture, representative and hint partitions use content-addressed names.
Older partition names remain readable. The root manifest describes the latest
export checkpoint, while the stored partitions retain earlier captures.
- `processing_state/prefix=XX/part=*.parquet`: immutable, resumable replay
  outcomes for digest representatives processed by the progressive enrichment
  workflow. Legacy `processing_state/prefix=XX.parquet` shards remain readable.
  These rows contain request state, retry timing and (when available) extracted
  article metadata; they do not replace the complete capture inventory.

  Replay states include `retrieved`, `validated`, `conflict`, `no_article`,
  `non_news`, `unsupported` and `unavailable`; they describe progressive
  processing, not editorial ranking. Unsupported document formats are
  scheduled for recheck after 90 days as parsers evolve. States apply to a
  digest representative; other captures with that digest inherit the same
  result through a digest join.

`digest_state` describes only digest identification: `identified`, `duplicate`,
or `invalid`. `page_state` is `pending`, `duplicate`, or `invalid`; it does not
claim that a page has been recovered, is a news article, or has a verified
publication date. Those facts belong in the replay state and the separate
verified-news dataset.

The dataset contains capture metadata and references only. It does not contain
the CDXJ source files, full article text, or photographs. A digest identifies
matching archived payloads; it is not an editorial relevance score or proof of
publication date.
