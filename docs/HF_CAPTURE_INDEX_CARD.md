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

- `captures/source_year=.../source_day=.../*.parquet`: one capture row with its
  source file, byte offset, capture timestamp, URL, digest, MIME type, digest
  state, and page-processing state.
- `digest_representatives/prefix=.../*.parquet`: one representative capture
  per distinct non-empty CDXJ content digest.

`digest_state` describes only digest identification: `identified`, `duplicate`,
or `invalid`. `page_state` is `pending`, `duplicate`, or `invalid`; it does not
claim that a page has been recovered, is a news article, or has a verified
publication date. Those facts belong in the separate verified-news dataset.

The dataset contains capture metadata and references only. It does not contain
the CDXJ source files, full article text, or photographs. A digest identifies
matching archived payloads; it is not an editorial relevance score or proof of
publication date.
