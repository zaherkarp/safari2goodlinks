"""Unit tests for the pure pieces: classifier, triage file, routing writers, readers."""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from html.parser import HTMLParser

import helpers  # noqa: F401  (puts lib/ on sys.path)
import collect
import route
import core
import destinations
from classify import Classifier
from triage import Item, parse, render

def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


RULES = {
    "category_rules": [
        {"category": "skip", "url_regex": "/login(/|$)"},
        {"category": "unsorted", "domains": ["docs.google.com"]},
        {"category": "note", "domains": ["stackoverflow.com"]},
        {"category": "bookmark", "domains": ["docs."]},
        {"category": "read", "domains": ["substack.com"]},
        {"category": "read", "url_regex": "/blog/"},
        {"category": "note", "title_regex": "\\brecipe\\b"},
    ]
}


class ClassifierTests(unittest.TestCase):
    def setUp(self):
        self.c = Classifier(RULES, warn=lambda m: None)

    def cat(self, url, title=""):
        return self.c.classify(url, title).category

    def test_rules_and_fallback(self):
        self.assertEqual(self.cat("https://stackoverflow.com/questions/1/x"), "note")
        self.assertEqual(self.cat("https://docs.python.org/3/library/re.html"), "bookmark")
        self.assertEqual(self.cat("https://foo.substack.com/p/bar"), "read")
        self.assertEqual(self.cat("https://example.com/blog/post"), "read")
        self.assertEqual(self.cat("https://example.com/x", "Best Bread Recipe"), "note")
        self.assertEqual(self.cat("https://example.com/some/page"), "unsorted")

    def test_first_match_wins_and_unsorted_exception(self):
        # docs.google.com would match "docs." -> bookmark, but the earlier
        # unsorted rule wins.
        self.assertEqual(self.cat("https://docs.google.com/document/d/abc"), "unsorted")

    def test_skip_beats_bare_domain_and_bare_domain_beats_rules(self):
        self.assertEqual(self.cat("https://example.com/login"), "skip")
        # Bare substack root is a place (bookmark) even though substack -> read.
        self.assertEqual(self.cat("https://foo.substack.com/"), "bookmark")
        self.assertEqual(self.cat("https://example.com"), "bookmark")
        self.assertEqual(self.cat("https://example.com/#top"), "bookmark")
        self.assertEqual(self.cat("https://example.com/?q=1"), "unsorted")

    def test_bare_domain_rule_can_be_disabled(self):
        c = Classifier({"bookmark_bare_domains": False}, warn=lambda m: None)
        self.assertEqual(c.classify("https://example.com/", "").category, "unsorted")

    def test_bad_rules_are_dropped_with_warning(self):
        msgs = []
        c = Classifier({"category_rules": [
            {"category": "nope", "domains": ["a"]},
            {"category": "read", "url_regex": "("},
            {"category": "read"},
        ]}, warn=msgs.append)
        self.assertEqual(len(msgs), 3)
        self.assertEqual(c.other_rules, [])


class TriageFileTests(unittest.TestCase):
    def test_round_trip_with_awkward_characters(self):
        items = [
            Item("A [weird] title \\ with (parens)", "https://e.com/wiki/Foo_(bar)", "read", ["window", "dev"]),
            Item("Plain", "https://e.com/x", "unsorted", ["device/iphone"]),
            Item("", "https://e.com/no-title", "note", []),
        ]
        state, parsed, warnings = parse(render(items, "2026-11-20 10:00"))
        self.assertEqual(state, "pending")
        self.assertEqual(warnings, [])
        self.assertEqual(parsed[0].title, "Plain")  # unsorted renders first
        weird = [p for p in parsed if p.category == "read"][0]
        self.assertEqual(weird.title, "A [weird] title \\ with (parens)")
        self.assertEqual(weird.url, "https://e.com/wiki/Foo_%28bar%29")
        self.assertEqual(weird.tags, ["window", "dev"])
        # Empty title falls back to the URL as link text.
        self.assertEqual([p for p in parsed if p.category == "note"][0].title, "https://e.com/no-title")

    def test_moving_a_line_changes_category_and_comment_is_kept(self):
        text = render([Item("T", "https://e.com/a", "read", ["x"])], "now")
        line = "- [T](https://e.com/a) `x`"
        text = text.replace(line + "\n", "")
        text = text.replace("## note\n", "## note\n" + line + " why this matters\n")
        _s, parsed, _w = parse(text)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].category, "note")
        self.assertEqual(parsed[0].comment, "why this matters")

    def test_unknown_section_is_kept_as_unsorted(self):
        # e.g. a category renamed in config while lines were pending:
        # keep the line (as unsorted) rather than lose the tab on apply.
        text = "- [Z](https://e.com/z)\n## later\n- [T](https://e.com/a)\n## read\n- [U](https://e.com/b)\n"
        _s, parsed, warnings = parse(text)
        self.assertEqual([(p.category, p.url) for p in parsed],
                         [("unsorted", "https://e.com/z"), ("unsorted", "https://e.com/a"), ("read", "https://e.com/b")])
        self.assertEqual(len(warnings), 2)

    def test_custom_categories_and_help_comment(self):
        desc = {"read": "GoodLinks", "movie": "media/x.md (MOVIES)", "skip": "nowhere"}
        text = render([Item("Dune", "https://imdb.com/title/tt1/", "movie")], "now", descriptions=desc)
        self.assertRegex(text, r"movie\s+-> media/x\.md \(MOVIES\)")
        self.assertLess(text.index("## unsorted"), text.index("## read"))
        self.assertLess(text.index("## read"), text.index("## movie"))
        _s, parsed, w = parse(text, tuple(desc))
        self.assertEqual((parsed[0].category, w), ("movie", []))


class CoreTests(unittest.TestCase):
    def test_url_key(self):
        self.assertEqual(core.url_key("https://e.com/a#x"), core.url_key("https://e.com/a"))
        self.assertEqual(core.url_key("https://e.com/F_(b)"), core.url_key("https://e.com/F_%28b%29"))
        self.assertNotEqual(core.url_key("https://e.com/a?x=1"), core.url_key("https://e.com/a"))

    def test_content_tags(self):
        r = core.TagRules({"domain_tags": {"github.com": ["Dev"]},
                           "keyword_tags": [{"pattern": "rfc", "tags": ["rfc", "dev"]}]})
        self.assertEqual(r.content_tags("https://github.com/rfc", "x"), ["dev", "rfc"])


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs, self.folders = [], []
        self._in_h3 = False

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.hrefs.append(dict(attrs)["href"])
        self._in_h3 = tag == "h3"

    def handle_data(self, data):
        if self._in_h3 and data.strip():
            self.folders.append(data.strip())
            self._in_h3 = False


class RouteTests(unittest.TestCase):
    def test_bookmarks_html_parses_and_escapes(self):
        items = [Item("A & <B>", 'https://e.com/?a=1&b="2"', "bookmark")]
        p = _Links()
        p.feed(destinations.bookmarks_html(items, "From tabs X"))
        self.assertEqual(p.hrefs, ['https://e.com/?a=1&b="2"'])
        self.assertEqual(p.folders, ["From tabs X"])

    def test_inboxes_append_and_never_rewrite(self):
        with tempfile.TemporaryDirectory() as d:
            note = os.path.join(d, "Tab inbox.md")
            with open(note, "w") as f:
                f.write("# Tab inbox\n\nhand-written line\n")
            destinations.write_list({"type": "list", "file": "Tab inbox.md"},
                                    [Item("T", "https://e.com/a", "note", ["window"], "because")], d, "2026-11-20")
            text = _read(note)
            self.assertTrue(text.startswith("# Tab inbox\n\nhand-written line\n"))
            self.assertIn("## 2026-11-20\n\n- [T](https://e.com/a) `window` because\n", text)

            os.mkdir(os.path.join(d, "bookmarks"))
            bm = os.path.join(d, "bookmarks", "Bookmarks inbox.md")
            destinations.write_list(
                {"type": "list", "file": "bookmarks/Bookmarks inbox.md", "group_by_tag": True, "tags": False},
                [Item("Shop", "https://rei.com/", "bookmark", ["device/iphone", "gear"]),
                 Item("Docs", "https://docs.x.org/", "bookmark", ["window"])], d, "2026-11-20")
            text = _read(bm)
            self.assertTrue(text.startswith("# Bookmarks inbox\n"))  # default header from file name
            self.assertIn("### gear\n- [Shop](https://rei.com/)\n", text)
            self.assertIn("### other\n- [Docs](https://docs.x.org/)\n", text)

    def test_missing_folder_created_inside_vault_but_missing_vault_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            path = destinations.write_list({"type": "list", "file": "tabs/x.md"}, [Item("T", "https://e.com", "note")], d, "d")
            self.assertTrue(os.path.isfile(path))
            with self.assertRaises(FileNotFoundError):
                destinations.write_list({"type": "list", "file": "x.md"}, [Item("T", "https://e.com", "note")],
                                        os.path.join(d, "no-such-vault"), "d")

    def test_html_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            a = destinations.write_safari_bookmarks({"dir": d}, [Item("T", "https://e.com", "bookmark")], "s")
            b = destinations.write_safari_bookmarks({"dir": d}, [Item("T", "https://e.com", "bookmark")], "s")
            self.assertNotEqual(a, b)

    def test_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            led = route.Ledger(os.path.join(d, "l.db"))
            self.assertFalse(led.seen("https://e.com/a"))
            led.record("https://e.com/a#frag", "T", "read")
            led.record("https://e.com/a", "T", "note")  # replace, not duplicate
            self.assertTrue(led.seen("https://e.com/a#other"))
            self.assertEqual(led.counts(), {"note": 1})
            led.close()


class MediaListTests(unittest.TestCase):
    """The media inbox must be exactly what enrich_media.py reads."""

    def test_clean_media_title(self):
        c = destinations.clean_media_title
        self.assertEqual(c("Dune: Part Two (2024) - IMDb", "https://www.imdb.com/title/tt1/"), "Dune: Part Two (2024)")
        self.assertEqual(c("\u200eBerserk | Manga - MyAnimeList.net", "https://myanimelist.net/manga/2"), "Berserk")
        # Rightmost separator first: the real title keeps its own " | ".
        self.assertEqual(c("Foo | Bar - IMDb", "https://www.imdb.com/title/tt1/"), "Foo | Bar")
        # A kind word alone is kept when no site name was stripped.
        self.assertEqual(c("Akira - Manga", "https://example.com/x"), "Akira - Manga")
        self.assertEqual(c("Blood Meridian by Cormac McCarthy | Goodreads", "https://www.goodreads.com/book/show/1"),
                         "Blood Meridian by Cormac McCarthy")
        self.assertEqual(c("Hollow Knight [Steam]", "https://store.steampowered.com/app/1"), "Hollow Knight (Steam)")
        self.assertEqual(c("Save 50% on Hollow Knight on Steam", "https://store.steampowered.com/app/1"), "Hollow Knight")
        self.assertEqual(c("Frieren: Beyond Journey's End (TV Series 2023\u2013 ) - IMDb", "https://www.imdb.com/title/tt2/"),
                         "Frieren: Beyond Journey's End (2023)")
        self.assertEqual(c("Chernobyl (TV Mini Series 2019) - IMDb", "https://www.imdb.com/title/tt3/"), "Chernobyl (2019)")
        self.assertEqual(c("Some Clip (Video) - IMDb", "https://www.imdb.com/title/tt4/"), "Some Clip")
        self.assertEqual(c("Plain - Title", "https://example.com/x"), "Plain - Title")  # no site name: kept
        self.assertEqual(c("", "https://example.com/x"), "https://example.com/x")

    def test_clean_media_title_reduces_reader_pages_to_the_series(self):
        c = destinations.clean_media_title
        u = "https://mangaplus.shueisha.co.jp/viewer/1"
        self.assertEqual(c("(#015) Monkey Hunting | MANGA Plus", u), "Monkey Hunting")
        self.assertEqual(c("11 | Chapter 220: Berserk", "https://example.com/x"), "Berserk")
        self.assertEqual(c("4 | Chapter 4: Kikai Shikake no Senmetsu Shoujo", "https://example.com/x"),
                         "Kikai Shikake no Senmetsu Shoujo")
        self.assertEqual(c("Berserk - Chapter 220", "https://example.com/x"), "Berserk")
        self.assertEqual(c("Berserk - Chapter 220.5", "https://example.com/x"), "Berserk")
        self.assertEqual(c("Berserk: Ch.12", "https://example.com/x"), "Berserk")
        # Left alone: real titles the patterns must not damage.
        for t in ("Spider-Man: Far From Home", "Sweet Home", "Welcome Home: A Story",
                  "(500) Days of Summer", "(12) Angry Men", "(2001) A Space Odyssey",
                  "It: Chapter Two", "Chapter 7: The Movie", "Chapter and Verse", "Home"):
            self.assertEqual(c(t, "https://example.com/x"), t)
        # A long whitespace run stays fast (it was quadratic).
        import time
        t0 = time.time()
        c("1" + " " * 20000 + "|" + " " * 20000 + "x", "https://example.com/x")
        self.assertLess(time.time() - t0, 0.5)
        self.assertEqual(c("Home Alone (1990)", "https://example.com/x"), "Home Alone (1990)")

    def test_insert_creates_sections_and_respects_topics(self):
        ins = destinations.insert_media_lines
        t = ins("# Inbox\n\nprose\n", "MOVIES", None, ["- [A](u1)"])
        self.assertEqual(t, "# Inbox\n\nprose\n\n## MOVIES\n- [A](u1)\n")
        t = ins(t, "BOOKS", "Manga", ["- [M1](u2)"])
        t = ins(t, "BOOKS", None, ["- [B1](u3)"])      # must go ABOVE ### Manga
        t = ins(t, "BOOKS", "Manga", ["- [M2](u4)"])   # end of the Manga block
        t = ins(t, "MOVIES", None, ["- [A2](u5)"])
        self.assertEqual(t, "# Inbox\n\nprose\n\n## MOVIES\n- [A](u1)\n- [A2](u5)\n\n"
                            "## BOOKS\n- [B1](u3)\n\n### Manga\n- [M1](u2)\n- [M2](u4)\n")

    def test_section_match_is_case_insensitive(self):
        t = destinations.insert_media_lines("## Movies\n- [A](u1)\n\n## SHOWS\n- [S](u2)\n", "MOVIES", None, ["- [B](u3)"])
        self.assertEqual(t, "## Movies\n- [A](u1)\n- [B](u3)\n\n## SHOWS\n- [S](u2)\n")

    def test_write_media_list_dedupes_and_matches_generator_format(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "media"))
            dest = {"type": "media_list", "file": "media/inbox.md", "section": "BOOKS", "subsection": "Manga"}
            items = [Item("Berserk [Deluxe] | Manga - MyAnimeList.net", "https://myanimelist.net/manga/2/Berserk",
                          "manga", ["window"], "a comment")]
            path = destinations.write_media_list(dest, items, d)
            destinations.write_media_list(dest, items, d)  # second run: no duplicate
            text = _read(path)
            self.assertEqual(text.count("myanimelist.net/manga/2"), 1)
            line = "- [Berserk (Deluxe)](https://myanimelist.net/manga/2/Berserk)"
            self.assertIn("## BOOKS\n\n### Manga\n" + line + "\n", text)
            # The exact patterns enrich_media.parse_input_file uses:
            entry = re.sub(r"^[-*]\s+", "", line)
            self.assertIsNotNone(re.match(r"^\[([^\]]+)\]\(([^)]+)\)$", entry))


class CategoryConfigTests(unittest.TestCase):
    def test_validation(self):
        ok = {"read": {"send": [{"type": "goodlinks"}]}, "skip": {"send": []}}
        destinations.validate_categories(ok)
        bad = [
            {},
            {"Read": {"send": []}},
            {"unsorted": {"send": []}},
            {"x": {"send": [{"type": "email"}]}},
            {"x": {"send": [{"type": "list"}]}},
            {"x": {"send": [{"type": "media_list", "file": "m.md"}]}},
            {"x": {"send": "goodlinks"}},
        ]
        for cats in bad:
            with self.assertRaises(destinations.ConfigError, msg=cats):
                destinations.validate_categories(cats)

    def test_describe(self):
        cat = {"send": [{"type": "safari_bookmarks"}, {"type": "list", "file": "b.md"}]}
        self.assertEqual(destinations.describe_category(cat), "Safari import file + b.md")
        self.assertEqual(destinations.describe_category({"send": []}), "nowhere (never shown again)")
        self.assertEqual(destinations.describe({"type": "media_list", "file": "m.md", "section": "BOOKS",
                                                "subsection": "Manga"}), "m.md (BOOKS / Manga)")


class ReaderTests(unittest.TestCase):
    def test_window_lines(self):
        recs = collect.parse_window_lines("1\nA\nhttps://a\n2\n\nhttps://b\n")
        self.assertEqual([r["url"] for r in recs], ["https://a", "https://b"])
        self.assertEqual(recs[1]["title"], "")
        with self.assertRaises(collect.CollectError):
            collect.parse_window_lines("1\nA\n")

    def test_icloud_reader(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "CloudTabs.db")
            helpers.make_cloudtabs_db(db, {
                "Z's iPhone": [("A", "https://a.com/x"), ("B", "https://b.com/y")],
                "Old iPad": [("C", "https://c.com/z")],
            })
            recs = collect.from_icloud(db, exclude_devices=["old ipad"])
            self.assertEqual([r["url"] for r in recs], ["https://a.com/x", "https://b.com/y"])
            self.assertEqual(recs[0]["source"], "device/z's-iphone")

    def test_tab_groups_reader(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "SafariTabs.db")
            helpers.make_safaritabs_db(db, {
                "Research": [("R1", "https://r.com/1"), ("R2", "https://r.com/2")],
                "": [("unnamed", "https://u.com/1")],
                "Shopping": [("S1", "https://s.com/1")],
            })
            recs = collect.from_tab_groups_db(db, "tg/{group}", exclude_groups=["shopping"])
            self.assertEqual([(r["source"], r["url"]) for r in recs],
                             [("tg/research", "https://r.com/1"), ("tg/research", "https://r.com/2")])

    def test_tabs_inside_wrapper_folder_belong_to_the_group(self):
        # Real Safari nests some tabs in a "TopScopedBookmarkList" folder
        # inside the group. They must be filed under the group, not under a
        # group named after the folder. An empty wrapper must add nothing.
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "SafariTabs.db")
            helpers.make_safaritabs_db(db, {
                "Kiddos": [("direct", "https://k.com/direct")],
                "Cook": [],
            })
            helpers.add_wrapper_folder(db, "Kiddos", [("w1", "https://k.com/w1"), ("w2", "https://k.com/w2")])
            helpers.add_wrapper_folder(db, "Cook")
            recs = collect.from_tab_groups_db(db, "tg/{group}")
            self.assertEqual(sorted((r["source"], r["url"]) for r in recs), [
                ("tg/kiddos", "https://k.com/direct"),
                ("tg/kiddos", "https://k.com/w1"),
                ("tg/kiddos", "https://k.com/w2"),
            ])

    def test_schema_mismatch_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "CloudTabs.db")
            import sqlite3
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE cloud_tabs (id INTEGER)")
            conn.commit()
            conn.close()
            with self.assertRaises(collect.CollectError) as cm:
                collect.from_icloud(db)
            self.assertIn("schema may have changed", str(cm.exception))

    def test_missing_db_is_a_clear_error(self):
        with self.assertRaises(collect.CollectError):
            collect.from_icloud("/nonexistent/CloudTabs.db")


class CleanUrl(unittest.TestCase):
    def test_tracking_parameters_are_removed_and_the_rest_kept_exactly(self):
        f = core.clean_url
        self.assertEqual(f("https://a.com/p?utm_source=nl&id=7&utm_medium=email"), "https://a.com/p?id=7")
        self.assertEqual(f("https://a.com/p?hashed_user=abc&mc_eid=1&mc_cid=2"), "https://a.com/p")
        self.assertEqual(f("https://a.com/p?q=a%20b&FBCLID=x&page=2#top"), "https://a.com/p?q=a%20b&page=2#top")
        self.assertEqual(f("https://a.com/p?cndid=9&share_id=z&ref_src=tw"), "https://a.com/p")

    def test_urls_without_tracking_are_returned_unchanged(self):
        for u in ("https://a.com/p", "https://a.com/p?id=7&x", "https://a.com/p#frag",
                  "https://a.com/?p=9170", "https://a.com/p?utmost=1"):
            self.assertEqual(core.clean_url(u), u)


class EnrichCommand(unittest.TestCase):
    CFG = {"vault_path": "/v", "enrich": {"repo": "/r", "inbox": "media/Tab media inbox.md",
                                          "out_items": "media/items"}}

    def test_argv_points_the_enricher_at_the_inbox_and_the_dashboard_folder(self):
        import enrich
        argv = enrich.enrich_argv(self.CFG)
        self.assertEqual(argv[:6], ["uv", "run", "--project", "/r", "python", "/r/enrich_media.py"])
        self.assertEqual(argv[argv.index("--input") + 1], "/v/media/Tab media inbox.md")
        self.assertEqual(argv[argv.index("--out-items") + 1], "media/items")
        self.assertNotIn("--dry-run", argv)

    def test_flags_are_passed_through(self):
        import enrich
        argv = enrich.enrich_argv(self.CFG, dry_run=True, no_enrich=True)
        self.assertIn("--dry-run", argv)
        self.assertIn("--no-enrich", argv)

    def test_missing_inbox_is_a_clear_error_and_runs_nothing(self):
        import enrich
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "enrich_media.py"), "w").close()
            cfg = {"vault_path": d, "enrich": {**self.CFG["enrich"], "repo": d}}
            with self.assertRaises(enrich.EnrichError) as cm:
                enrich.run_enrich(cfg)
            self.assertIn("does not exist", str(cm.exception))

    def test_missing_enricher_is_a_clear_error(self):
        import enrich
        with tempfile.TemporaryDirectory() as d:
            cfg = {"vault_path": d, "enrich": {**self.CFG["enrich"], "repo": d}}
            with self.assertRaises(enrich.EnrichError) as cm:
                enrich.run_enrich(cfg)
            self.assertIn("enrich_media.py not found", str(cm.exception))


    def test_partial_enrich_config_keeps_the_other_defaults(self):
        # Setting only enrich.repo must not wipe enrich.inbox / out_items.
        import json
        from importlib.machinery import SourceFileLoader
        root = os.path.join(os.path.dirname(__file__), "..")
        tt = SourceFileLoader("tab_triage_cli", os.path.join(root, "bin", "tab-triage")).load_module()
        with tempfile.TemporaryDirectory() as d:
            rules = os.path.join(d, "rules.json")
            with open(rules, "w") as f:
                json.dump({"enrich": {"repo": "/somewhere"}}, f)
            cfg = tt.load_config(rules)
        self.assertEqual(cfg["enrich"]["repo"], "/somewhere")
        self.assertEqual(cfg["enrich"]["inbox"], "media/Tab media inbox.md")
        self.assertEqual(cfg["enrich"]["out_items"], "media/items")


if __name__ == "__main__":
    unittest.main()
