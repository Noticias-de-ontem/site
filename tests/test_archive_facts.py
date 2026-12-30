import json
import gzip
import shutil
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from archive_news_index import ArchiveNewsIndex
from archive_page import clean, extract_article
from archive_routes import build, export_all, export_day, export_indexed, indexed_captures, other_captures


class ArchiveFactsTests(unittest.TestCase):
    def test_lead_photos_are_bound_to_the_source_snapshot(self):
        from archive_page import lead_photos
        raw = b"""<meta property="og:image" content="https://media.example/second.jpg">
        <aside><figure><img src="/other.jpg"></figure></aside>
        <header><figure><picture><img src="//arquivo.pt/noFrame/replay/20010101000000im_///media.example/photo.jpg">
        </picture></figure></header><meta name="twitter:image" content="https://media.example/logo.jpg">"""
        prefix = f"https://arquivo.pt/noFrame/replay/{self.stamp}im_/https://media.example/"
        self.assertEqual(lead_photos(raw, self.url, self.stamp), [prefix+"photo.jpg", prefix+"second.jpg"])
        self.assertFalse(lead_photos(raw, self.url, ""))

    def test_missing_snapshots_expire_and_do_not_consume_hourly_retries(self):
        import http_cache
        import sqlite3
        from contextlib import closing
        from archive_news_index import retry_time
        with patch("time.time", return_value=100):
            self.assertEqual(retry_time("no_article"), 0)
            self.assertEqual(retry_time("ReadTimeout"), 3700)
            self.assertEqual(retry_time("http_403"), 86500)
            self.assertEqual(retry_time("archive_http_403"), 86500)
            self.assertEqual(retry_time("publisher_http_403"), 86500)
            self.assertEqual(retry_time("publisher_blocked"), 86500)
            self.assertEqual(retry_time("http_404"), 100 + 86400 * http_cache.CACHE_EXPIRY_DAYS)
            self.assertEqual(retry_time("archive_http_404"), 100 + 86400 * http_cache.CACHE_EXPIRY_DAYS)
        path = self.root / "cache.db"
        with patch.object(http_cache, "CACHE_DB", str(path)), \
             patch.object(http_cache.requests, "get") as fetch, patch.object(http_cache, "random_chance_prune", return_value=False):
            http_cache.init_db()
            url = "https://arquivo.pt/example"
            with closing(sqlite3.connect(path)) as db:
                db.execute("INSERT INTO http_cache(cache_key,status_code) VALUES(?,404)", (url,))
                db.commit()
                self.assertEqual(http_cache.cached_get(url).status_code, 404)
                fetch.assert_not_called()
                db.execute("UPDATE http_cache SET created_at='2000-01-01'")
                db.commit()
            fetch.return_value = http_cache.CachedResponse(b"text", 200, url)
            self.assertEqual(http_cache.cached_get(url).status_code, 200)
            fetch.assert_called_once()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.index = ArchiveNewsIndex(self.root / "news.sqlite")
        self.url = "https://www.publico.pt/2022/01/04/noticia/arquivo?utm_source=xyz"
        self.stamp = "20220106112233"

    def page(self, head, codec="utf-8"):
        raw = f"""<html><head>{head}</head><body>
        <article><h1>António Silva anuncia decisão do Parlamento</h1>
        <p>O Parlamento alterou a legislação que regula o acesso aos serviços em todo o país.</p>
        </article></body></html>""".encode(codec)
        return extract_article(raw, self.url, self.stamp)

    def test_extract_and_find_across_days_without_scores(self):
        article = self.page('<meta property="article:published_time" content="2022-01-05T23:57:10-02:00">', "cp1252")
        article.update(_triage_score=5, relevance={"score": 99}, score=88, caption="generated")
        self.index.put(article)
        item, = self.index.for_day(1, 5)
        self.assertEqual(item["archive_capture_date"], "2022-01-06")
        self.assertEqual(item["source_url_date"], "2022-01-04")
        self.assertEqual(item["source_date_evidence"], "meta:article:published_time")
        self.assertIn("António Silva", item["people_candidates"])
        self.assertIn("Parlamento", item["institution_candidates"])
        self.assertIn("legislação", item["topic_terms"])
        self.assertEqual(item["content_mode"], "news_story")
        self.assertTrue(item["global_context"].startswith(item["summary"]))
        self.assertFalse({"_triage_score", "relevance", "caption", "score"} & item.keys())
        self.assertEqual(list(self.index.for_day(1, 6)), [])
        self.assertEqual(list(self.index.for_day(1, 4)), [])
        self.assertEqual(self.index.get(self.url.split("?")[0], self.stamp), item)
        self.index.put(dict(article, url="https://other.example/another"))
        self.assertEqual(self.index.duplicate_count(item), 2)

    def test_publication_dates_in_legacy_rfc_and_publisher_metadata(self):
        headline = '<meta property="article:published_time" content="Wed, 5 Jan 2022 23:37:54 -0300">'
        update = '<meta property="article:modified_time" content="Thu, 6 Jan 2022 12:00:00 GMT">'
        article = self.page(headline + update)
        self.assertEqual(article["source_published_at"], "2022-01-05")
        self.assertEqual(article["publication_evidence"][0][0], "Wed, 5 Jan 2022 23:37:54 -0300")
        self.assertFalse(self.page(headline.replace("Wed", "Thu"))["source_published_at"])
        self.assertFalse(self.page(update)["source_published_at"])
        meta = '<meta name="impresa:publishedDate" content="2022-01-04T17:22:05.001Z">'
        self.assertEqual(self.page(meta)["source_date_evidence"], "meta:impresa:publisheddate")
        self.assertEqual(self.page(headline + meta)["source_date_status"], "conflict")

    def test_header_publication_ignores_related_stories_and_subscription_prompts(self):
        body = """<article><header><h1>Uma notícia completa e original</h1>
        <p datetime="2022-01-04T12:05:00Z" itemprop="datePublished">4 de janeiro</p></header>
        <aside><header><p datetime="2022-01-05" itemprop="datePublished">Outra</p></header></aside>
        <p>Siga o tópico Cultura e receba um alerta assim que um novo artigo é publicado.</p>
        <p>A biblioteca central reabriu as portas ao público depois de um ano de obras.</p></article>"""
        article = extract_article(body.encode(), self.url, self.stamp)
        self.assertEqual(article["source_date_evidence"], "byline:datePublished")
        self.assertTrue(article["ai_summary"].startswith("A biblioteca"))
        self.assertNotIn("receba um alerta", article["global_context"])

    def test_date_never_inferred_from_url_capture_update_or_unrelated_time(self):
        item = self.page('<meta property="article:modified_time" content="2022-01-04">'
                         '<time datetime="2022-01-04"></time>'
                         '<script type="application/ld+json">{"@type":"Person","datePublished":"2022-01-04"}</script>')
        self.assertEqual(item["source_date_status"], "date_not_found")
        self.assertEqual(item["source_published_at"], "")
        for evidence in ("meta:article:modified_time", "url", "capture", ""):
            with self.assertRaises(ValueError):
                self.index.put(dict(item, source_published_at="2022-01-04", source_date_evidence=evidence))

    def test_repeated_conflicting_metadata_revokes_previous_date(self):
        initial = '<meta name="pubdate" content="2022-01-05">'
        self.index.put(self.page(initial))
        item = self.page(initial + '<meta name="pubdate" content="2022-01-04">')
        self.assertEqual(item["source_date_status"], "conflict")
        self.index.put(item)
        self.assertEqual(list(self.index.for_day(1, 5)), [])
        self.assertEqual(len(self.index.get(self.url, self.stamp)["publication_evidence"]), 2)
        self.assertEqual(self.page('<time class="published" datetime="2022-02-01"></time>')["source_date_status"], "conflict")

    def test_nested_jsonld_and_truncated_heading(self):
        item = self.page('<script type="application/ld+json">{"@graph":[{"@type":"NewsArticle",'
                         '"datePublished":"2022-01-05"}]}</script>')
        self.assertEqual(item["source_date_evidence"], "jsonld:datePublished")
        raw = "<article><h1>Uma notícia interrompida…</h1><p>" + item["ai_summary"] + "</p></article>"
        self.assertIsNone(extract_article(raw.encode(), self.url, self.stamp))

    def test_related_links_do_not_date_the_main_article(self):
        body = """<article><h1>Título completo da notícia principal</h1>
        <aside><time itemprop="datePublished" datetime="2022-01-03"></time></aside>
        <p>Este parágrafo contém o texto da notícia que se pretende guardar no índice.</p>
        </article><aside><meta itemprop="datePublished" content="2022-01-04"></aside>
        <article><time class="published" datetime="2022-01-05"></time>
        <p>Uma outra notícia cujo texto não pode fazer parte da notícia principal.</p></article>"""
        page = extract_article(body.encode(), self.url, self.stamp)
        self.assertEqual(page["source_published_at"], "2022-01-03")
        self.assertNotIn("outra notícia", page["global_context"])

    def test_legacy_publication_byline_excludes_updates_and_comments(self):
        body = """<div class="noticia-title entry"><h1>António Silva anuncia decisão do Parlamento</h1>
        <p class="date">04.01.2022 - 11:50 Por Redação</p></div>
        <div class="comentariotop"><p class="date">05.01.2022 - 12:00 Por leitor</p></div>
        <div class="meta-timestamp published"><time itemprop="dateCreated" datetime="04-01-2022 11:50:12"></time></div>
        <div class="meta-timestamp updated"><time itemprop="dateModified" datetime="05-01-2022 10:50:12"></time></div>
        <p>As alterações foram anunciadas pelo Parlamento e entram em vigor no próximo ano.</p>"""
        page = extract_article(body.encode(), self.url, self.stamp)
        self.assertEqual(page["source_published_at"], "2022-01-04")
        self.assertEqual(len(page["byline_evidence"]), 2)
        self.assertEqual({k for _, k in page["publication_evidence"]}, {"byline:article-title","time:published"})

    def test_regional_publication_label_and_boilerplate(self):
        body = """<head><meta property="og:description" content="Assine o nosso jornal para saber mais sobre este tema e sobre o país."></head>
        <article><h1>António Silva anuncia decisão do Parlamento</h1>
        <div class="main-article-data-inner"><span class="main-article-date-info">4 jan, 2022, 14:23</span></div>
        <p>As alterações foram anunciadas pelo Parlamento e entram em vigor no próximo ano.</p></article>"""
        page = extract_article(body.encode(), self.url, self.stamp)
        self.assertEqual(page["source_published_at"], "2022-01-04")
        self.assertTrue(page["ai_summary"].startswith("As alterações"))

    def test_routing_is_resumable_and_skips_changed_files(self):
        folder = self.root / "2022"
        folder.mkdir()
        path = folder / "01-06.cdxj"
        data = "pt,x) " + self.stamp + " " + json.dumps({"url": self.url}) + "\n"
        path.write_bytes(data.encode())
        build(self.root)
        with patch("archive_routes.scan", side_effect=AssertionError("unexpected rescan")):
            build(self.root)
        match, = other_captures(self.root, 1, 4)
        self.assertEqual(match, {"url": self.url, "timestamp": self.stamp})
        path.write_bytes((data + data).encode())
        self.assertEqual(list(other_captures(self.root, 1, 4)), [])
        build(self.root)
        self.assertEqual(len(list(other_captures(self.root, 1, 4))), 2)

    def test_portable_routes_are_only_discovery_hints(self):
        from publisher import _capture_candidate
        folder = self.root / "2022"
        folder.mkdir()
        (folder / "01-06.cdxj").write_text(json.dumps({"timestamp":self.stamp, "url":self.url}), encoding="utf-8")
        build(self.root)
        db = ArchiveNewsIndex(self.root / "archive_news_metadata.sqlite")
        db.put(self.page('<meta name="pubdate" content="2022-01-05">'))
        runner = self.root / "runner"
        (runner / "publication_routes").mkdir(parents=True)
        for day in (4, 5):
            route = export_day(self.root, 1, day)
            shutil.copyfile(route, runner / "publication_routes" / route.name)
            row, = other_captures(runner, 1, day)
            self.assertNotIn("summary", row)
            candidate = _capture_candidate(row, [{"domain":"publico.pt"}], set(), 1, day)
            self.assertEqual(candidate["timestamp"], self.stamp)
            self.assertNotIn("source_published_at", candidate)
        self.assertEqual(list(other_captures(runner, 1, 6)), [])

    def test_export_all_covers_every_month_day_including_leap_day(self):
        with patch("archive_routes.export_day", side_effect=lambda root, month, day: (month, day)) as export:
            days = export_all(self.root)
        self.assertEqual(len(days), 366)
        self.assertIn((2, 29), days)
        self.assertEqual(export.call_count, 366)

    def test_export_all_streams_each_archive_file_across_its_route_days(self):
        folder = self.root / "2022"
        folder.mkdir()
        first = "https://example.org/2022/01/04/story-a"
        second = "https://example.org/2022/01/05/story-b"
        rows = [
            ("20220106112233", first),
            ("20220106112234", second),
        ]
        (folder / "01-06.cdxj").write_text(
            "".join(f"{url} {stamp} " + json.dumps({"url": url}) + "\n" for stamp, url in rows),
            encoding="utf-8",
        )
        build(self.root)
        output = export_all(self.root)
        self.assertEqual(len(output), 366)
        for day, expected_url in ((4, first), (5, second)):
            with gzip.open(self.root / "publication_routes" / f"01-{day:02d}.jsonl.gz",
                           "rt", encoding="utf-8") as stream:
                pointers = [json.loads(line) for line in stream]
            self.assertEqual(len(pointers), 1)
            self.assertEqual(pointers[0]["url"], expected_url)
            self.assertNotIn("summary", pointers[0])

    def test_legacy_print_byline_requires_consistent_weekday_and_host(self):
        url = "https://jornal.publico.pt/arquivo"
        def read(weekday, host=url, extra=""):
            return extract_article(f"""<title>Edição antiga do jornal</title>{extra}
                <p><a name="topo"><strong>Uma decisão com consequências nacionais</strong></a>
                <sup>{weekday}, 11 de Dezembro de 2000</sup></p>
                <p>O Parlamento alterou a legislação que regula o acesso aos serviços em todo o país.</p>""".encode(),
                host, self.stamp)
        item = read("Segunda-feira")
        self.assertEqual(item["source_published_at"], "2000-12-11")
        self.assertEqual(item["source_date_evidence"], "byline:publico-print")
        self.assertEqual(item["title"], "Uma decisão com consequências nacionais")
        self.assertTrue(item["ai_summary"].startswith("O Parlamento"))
        self.assertFalse(read("Terça-feira")["source_published_at"])
        self.assertFalse(read("Segunda-feira", self.url)["source_published_at"])
        self.assertEqual(read("Segunda-feira", extra='<meta name="pubdate" content="2000-12-12">')
                         ["source_date_status"], "conflict")
        self.assertEqual(clean("\x93Aten\u00adção\x94\u200b"), "“Atenção”")

    def test_portable_index_is_only_a_fetch_hint_and_replays_every_known_pointer(self):
        from publisher import _capture_candidate, _replay_waves
        index = ArchiveNewsIndex(self.root / "archive_news_metadata.sqlite")
        page = self.page('<meta name="pubdate" content="2022-01-05">')
        for i in range(3):
            index.put(dict(page, url=f"https://legacy.example/{i}"))
        export_indexed(self.root)
        self.assertEqual(list(indexed_captures(self.root, 1, 6)), [])
        records = list(indexed_captures(self.root, 1, 5))
        self.assertEqual(len(records), 3)
        self.assertEqual(set(records[0]), {"route_day", "url", "timestamp"})
        items = [_capture_candidate(row, None, set(), 1, 5, indexed=True) for row in records]
        self.assertTrue(all(i["verified_pointer"] and "source_published_at" not in i for i in items))
        seen = []
        def replay(art):
            seen.append(art["url"])
            return dict(page, url=art["url"], source_published_at="2022-01-04"), ""
        self.assertEqual(next(_replay_waves(items, [], self.index, replay, 1, 5, 1)), [])
        self.assertEqual(len(seen), 3)

    def test_full_scan_resumes_and_retries_without_date_or_url_filters(self):
        from archive_scan import scan
        path = self.root / "2022" / "01-06.cdxj"
        path.parent.mkdir()
        def line(i):
            return f'org {self.stamp} {json.dumps({"url": f"https://legacy.example/{i}"})}\n'
        path.write_text("".join(line(i) for i in range(4)), encoding="utf-8")
        seen = []
        def replay(art):
            seen.append(art["url"].split("/")[-1])
            if len(seen) == 1:
                return None, "http_429"
            page = self.page('<meta name="pubdate" content="2022-01-05">')
            return dict(page, url=art["url"]), ""
        self.assertEqual(scan(self.root, 4, replay, pause=0)["requests"], 1)
        self.assertEqual(scan(self.root, 2, replay, pause=0)["requests"], 2)
        self.assertEqual(seen, ["0", "1", "2"])
        index = ArchiveNewsIndex(self.root / "archive_news_metadata.sqlite")
        with index._connection() as db:
            db.execute("UPDATE replay_attempts SET retry_after=0")
            db.execute("UPDATE scan_retries SET retry_at=0")
        self.assertEqual(scan(self.root, 4, replay, pause=0)["requests"], 2)
        self.assertEqual(scan(self.root, 4, replay, pause=0)["requests"], 0)
        self.assertEqual(len(list(index.for_day(1, 5))), 4)
        self.assertEqual(list(index.for_day(1, 6)), [])
        from archive_index_report import report
        build(self.root)
        coverage = report(self.root)["progressive_scan"]
        self.assertEqual(coverage["files_finished"], 1)
        self.assertEqual(coverage["bytes_read"], path.stat().st_size)
        self.assertEqual(coverage["pending_retries"], 0)
        path.write_text(line(1) + line(4), encoding="utf-8")
        self.assertEqual(report(self.root)["progressive_scan"]["files_started"], 0)
        self.assertEqual(scan(self.root, 5, replay, pause=0)["requests"], 1)
        self.assertEqual(seen[-1], "4")

    def test_processed_and_failed_pages_do_not_starve_new_candidates(self):
        from publisher import _replay_waves
        items = [dict(timestamp=self.stamp, url=f"https://example.org/{i}") for i in range(6)]
        seen = []
        def replay(art):
            seen.append(art["url"])
            if art == items[0]:
                return None, "no_article"
            if art == items[1]:
                return None, "Timeout"
            row = self.page('<meta name="pubdate" content="2022-01-05">')
            return self.index.describe(dict(row, url=art["url"])), ""
        def next_batch():
            return next(_replay_waves(items, list(self.index.for_day(1,5)), self.index, replay, 1, 5, 2))
        self.assertEqual(next_batch(), [])
        self.assertEqual(len(next_batch()), 2)
        resumed = iter(_replay_waves(items, list(self.index.for_day(1,5)), self.index, replay, 1, 5, 2))
        known = next(resumed)
        later = list(resumed)
        self.assertEqual(len(known), 2)  # verified facts are emitted before replay
        self.assertEqual(sum(len(batch) for batch in later), 2)
        self.assertCountEqual([row["url"] for row in known + [r for batch in later for r in batch]],
                              [f"https://example.org/{i}" for i in range(2, 6)])
        self.assertCountEqual(seen, [a["url"] for a in items])
        keys = [self.index.key_for(a["url"], self.stamp) for a in items]
        done, later = self.index.replay_state(keys, now=10**11)
        self.assertFalse(later)
        self.assertNotIn(keys[1], done)
        with self.index._connection() as db:
            db.execute("UPDATE articles SET extractor=0")
        self.assertEqual(list(self.index.for_day(1,5)), [])
        self.assertEqual(self.index.replay_state(keys, now=10**11)[0], {keys[0]})

    def test_archive_outage_returns_verified_articles_without_exhausting_replay(self):
        from publisher import _replay_waves
        items = [dict(timestamp=self.stamp, url=f"https://example.org/{i}") for i in range(100)]
        known = [dict(url="https://known.example/article", archive_capture_at=self.stamp)]
        calls = []
        def limited(article):
            calls.append(article)
            return None, "archive_http_429"
        with patch("time.sleep"), patch.dict("os.environ", {"ARQUIVO_REPLAY_WORKERS": "3"}):
            waves = iter(_replay_waves(items, known, None, limited, 1, 5, 5))
            self.assertEqual(next(waves), known)
            self.assertEqual(calls, [])
            list(waves)
        self.assertEqual(len(calls), 12)
