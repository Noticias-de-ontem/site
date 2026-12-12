import json
import gzip
import shutil
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from archive_news_index import ArchiveNewsIndex
from archive_page import extract_article
from archive_routes import build, export_all, export_day, other_captures


class ArchiveFactsTests(unittest.TestCase):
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
        self.assertEqual(len(next_batch()), 4)
        self.assertEqual(len(next_batch()), 4)
        self.assertCountEqual(seen, [a["url"] for a in items])
        keys = [self.index.key_for(a["url"], self.stamp) for a in items]
        done, later = self.index.replay_state(keys, now=10**11)
        self.assertFalse(later)
        self.assertNotIn(keys[1], done)
        with self.index._connection() as db:
            db.execute("UPDATE articles SET extractor=0")
        self.assertEqual(list(self.index.for_day(1,5)), [])
        self.assertEqual(self.index.replay_state(keys, now=10**11)[0], {keys[0]})
