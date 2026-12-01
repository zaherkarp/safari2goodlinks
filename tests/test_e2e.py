"""End-to-end runs of bin/tab-triage with fake osascript/open.

These exercise the real command-line entry points: argument parsing,
config loading, collect -> edit -> apply, the ledger across runs, and the
the destinations each category sends to.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

import helpers

TRIAGE = os.path.join(helpers.REPO, "bin", "tab-triage")


class Env:
    """A temp sandbox: fake binaries, fixture DBs, a fake vault, and a rules
    file pointing every path into the sandbox."""

    def __init__(self, d, window_tabs, icloud=None, groups=None):
        self.d = d
        self.bin = os.path.join(d, "bin")
        self.open_log = helpers.install_fakes(self.bin, window_tabs)
        self.vault = os.path.join(d, "vault")
        os.makedirs(os.path.join(self.vault, "bookmarks"))
        os.makedirs(os.path.join(self.vault, "media"))
        self.downloads = os.path.join(d, "Downloads")
        os.makedirs(self.downloads)
        self.triage = os.path.join(d, "triage", "triage.md")
        cloud = os.path.join(d, "CloudTabs.db")
        tabs_db = os.path.join(d, "SafariTabs.db")
        helpers.make_cloudtabs_db(cloud, icloud or {})
        helpers.make_safaritabs_db(tabs_db, groups or {})

        with open(os.path.join(helpers.REPO, "config", "rules.json")) as f:
            cfg = json.load(f)
        cfg.update({
            "vault_path": self.vault,
            "triage_file": self.triage,
            "ledger": os.path.join(d, "ledger.db"),
        })
        for dest in cfg["categories"]["bookmark"]["send"]:
            if dest["type"] == "safari_bookmarks":
                dest["dir"] = self.downloads
        # The repo's config is the owner's personal one (loose windows may be
        # off there); the sandbox always reads windows from the fake Safari.
        cfg["sources"]["windows"] = True
        cfg["sources"]["tab_groups"]["db_path"] = tabs_db
        cfg["sources"]["icloud"]["db_path"] = cloud
        cfg["throttle_ms"] = 0
        self.rules = os.path.join(d, "rules.json")
        self.save_config(cfg)
        self.env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"])

    def config(self):
        with open(self.rules) as f:
            return json.load(f)

    def save_config(self, cfg):
        with open(self.rules, "w") as f:
            json.dump(cfg, f)
        self.categories = tuple(cfg.get("categories", ("read", "note", "bookmark", "skip")))

    def run(self, *args):
        return subprocess.run([TRIAGE, "--rules", self.rules, *args],
                              capture_output=True, text=True, env=self.env, cwd=self.d)

    def read(self, *parts):
        with open(os.path.join(*parts)) as f:
            return f.read()


WINDOW_TABS = [
    (1, "Some Essay", "https://writer.substack.com/p/some-essay"),
    (1, "python - How to x - Stack Overflow", "https://stackoverflow.com/questions/1/how-to-x"),
    (1, "REI", "https://www.rei.com/"),
    (2, "Sign in", "https://example.com/login"),
    (2, "Odd page", "https://example.com/some/page"),
    (2, "Local", "http://localhost:3000/"),          # skipped by skip_url_regex
    (2, "Some Essay (dup)", "https://writer.substack.com/p/some-essay#comments"),
]


class TriageE2E(unittest.TestCase):
    def test_collect_edit_apply_and_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, WINDOW_TABS,
                    icloud={"Z's iPhone": [("Paper", "https://arxiv.org/abs/2401.00001")]},
                    groups={"Research": [("Talk", "https://www.youtube.com/watch?v=abc")]})

            # --- collect ------------------------------------------------
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            text = e.read(e.triage)
            self.assertIn("state=pending", text)
            # Duplicate (same page, #fragment) merged into one line.
            self.assertEqual(text.count("writer.substack.com/p/some-essay"), 1)
            self.assertNotIn("localhost", text)
            self.assertIn("`device/z's-iphone`", text)
            self.assertIn("`tg/research`", text)
            self.assertIn("Duplicates merged:   1", r.stderr)

            # --- edit: move the unsorted page to "note" with a comment ----
            line = "- [Odd page](https://example.com/some/page) `window`"
            self.assertIn(line, text)
            text = text.replace(line + "\n", "")
            text = text.replace("## note\n", "## note\n" + line + " check the table\n")
            with open(e.triage, "w") as f:
                f.write(text)

            # A second collect before apply keeps the edit and adds only
            # the new tab.
            helpers.set_window_tabs(e.bin, WINDOW_TABS + [(3, "New one", "https://new.example/a/b")])
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            merged = e.read(e.triage)
            self.assertIn(line + " check the table", merged)
            self.assertIn("new.example/a/b", merged)
            self.assertIn("New tabs:            1", r.stderr)

            # --- apply ----------------------------------------------------
            r = e.run("apply")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("status=OK", r.stderr)

            gl = e.read(e.open_log)
            self.assertIn("-Ra GoodLinks", gl)
            self.assertIn("goodlinks://x-callback-url/save", gl)
            self.assertIn("arxiv.org", gl)       # read: paper rule
            self.assertIn("youtube.com", gl)     # read: video rule

            note = e.read(e.vault, "Tab inbox.md")
            self.assertIn("stackoverflow.com/questions/1/how-to-x", note)
            self.assertIn("[Odd page](https://example.com/some/page) `window` check the table", note)

            bm = e.read(e.vault, "bookmarks", "Bookmarks inbox.md")
            self.assertIn("[REI](https://www.rei.com/)", bm)
            html_files = os.listdir(e.downloads)
            self.assertEqual(len(html_files), 1)
            self.assertIn("https://www.rei.com/", e.read(e.downloads, html_files[0]))

            self.assertIn("state=applied", e.read(e.triage))

            # --- second collect: everything routed is hidden ---------------
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            # 7 routed tabs hidden; the new tab was left unsorted, so it
            # is carried forward and is the only line left.
            self.assertIn("Already routed:      7", r.stderr)
            self.assertIn("Already in file:     1", r.stderr)
            left = e.read(e.triage)
            self.assertEqual(left.count("](https://"), 1)
            self.assertIn("new.example/a/b", left)

            r = e.run("status")
            self.assertIn("total=7", r.stdout)

    def test_apply_failure_keeps_items_for_retry(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, WINDOW_TABS)
            self.assertEqual(e.run("collect").returncode, 0)
            # Break the bookmark destination: a FILE where its folder should be.
            os.rmdir(os.path.join(e.vault, "bookmarks"))
            with open(os.path.join(e.vault, "bookmarks"), "w") as f:
                f.write("not a folder")
            r = e.run("apply")
            self.assertEqual(r.returncode, 2)
            self.assertIn("status=PARTIAL_FAILURE", r.stderr)
            left = e.read(e.triage)
            self.assertIn("state=pending", left)
            self.assertIn("rei.com", left)           # failed bookmark kept
            self.assertNotIn("stackoverflow", left)  # routed note removed

    def test_apply_limit_routes_a_batch_and_keeps_the_rest(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, WINDOW_TABS)
            self.assertEqual(e.run("collect").returncode, 0)
            # WINDOW_TABS has three routable lines: an essay, a Stack Overflow
            # page and REI. Apply them one at a time.
            r = e.run("apply", "--limit", "1")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertRegex(r.stderr, r"deferred:\s+2 left in the file")
            # Done line: held = sorting still needed, deferred = next batches.
            self.assertRegex(r.stderr, r"saved=2 held=1 deferred=2 ")
            self.assertIn("state=pending", e.read(e.triage))
            self.assertEqual(len(e.read(e.bin, "close.log").split()), 1)

            r = e.run("apply", "--limit", "1")
            self.assertRegex(r.stderr, r"deferred:\s+1 left in the file")

            r = e.run("apply")                       # no limit: the last one
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("deferred:", r.stderr)
            self.assertIn("state=applied", e.read(e.triage))
            self.assertEqual(len(e.read(e.bin, "close.log").split()), 3)

    def test_apply_limit_dry_run_reports_what_waits(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, WINDOW_TABS)
            self.assertEqual(e.run("collect").returncode, 0)
            r = e.run("apply", "--dry-run", "--limit", "1")
            self.assertIn("2 more wait for the next apply", r.stderr)

    def test_tracking_is_stripped_and_manga_in_a_read_group_goes_to_manga(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"to read": [
                ("Article", "https://blog.example.com/post?utm_source=nl&hashed_user=SECRET&id=7"),
                ("Chapter 90", "https://www.mangaread.org/manga/some-title/chapter-90/"),
            ]})
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            from triage import parse
            _s, items, _w = parse(e.read(e.triage), e.categories)
            self.assertEqual({it.title: it.category for it in items},
                             {"Article": "read", "Chapter 90": "manga"})

            r = e.run("apply")
            self.assertEqual(r.returncode, 0, r.stderr)
            sent = e.read(e.open_log)
            self.assertIn("blog.example.com", sent)
            self.assertNotIn("SECRET", sent)
            self.assertNotIn("utm_", sent)
            self.assertIn("id%3D7", sent)            # real parameters survive
            inbox = e.read(e.vault, "media", "Tab media inbox.md")
            self.assertIn("mangaread.org/manga/some-title/chapter-90/", inbox)

    def test_groups_report_lists_only_fully_saved_groups_as_safe(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={
                "to read": [("Essay", "https://blog.example.com/essay"),
                            ("Local", "http://localhost:3000/")],   # skip rule: never saved
                "keebs": [("Board", "https://keebs.example.com/board")],
            })
            self.assertEqual(e.run("collect").returncode, 0)
            r = e.run("groups")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Safe to delete in Safari (0)", r.stdout)   # nothing applied yet

            self.assertEqual(e.run("apply").returncode, 0)
            r = e.run("groups", "--tabs")
            self.assertIn("Safe to delete in Safari (1)", r.stdout)
            self.assertRegex(r.stdout, r"keebs\s+\(1 tabs\)")
            # "to read" still has the localhost tab that nothing saved.
            self.assertRegex(r.stdout, r"to-read\s+1 of 2 saved; 0 held, 1 not in the file")
            self.assertIn("Local", r.stdout.split("Keep")[1])

    def test_missing_source_is_a_warning_not_a_failure(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, WINDOW_TABS)
            os.remove(os.path.join(d, "CloudTabs.db"))
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Warning: icloud: not found", r.stderr)

    def test_dry_runs_write_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, WINDOW_TABS)
            r = e.run("collect", "--dry-run")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("why: Q&A answer", r.stdout)
            self.assertFalse(os.path.exists(e.triage))
            e.run("collect")
            r = e.run("apply", "--dry-run")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(os.path.exists(e.open_log))
            self.assertFalse(os.path.exists(os.path.join(e.vault, "Tab inbox.md")))


class MediaE2E(unittest.TestCase):
    MEDIA_TABS = [
        (1, "Dune: Part Two (2024) - IMDb", "https://www.imdb.com/title/tt15239678/"),
        (1, "Frieren: Beyond Journey's End (TV Series 2023- ) - IMDb", "https://www.imdb.com/title/tt22248376/"),
        (1, "Berserk | Manga - MyAnimeList.net", "https://myanimelist.net/manga/2/Berserk"),
        (1, "Hollow Knight on Steam", "https://store.steampowered.com/app/367520/Hollow_Knight/"),
    ]

    def test_media_tabs_reach_the_inbox_in_generator_format(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, self.MEDIA_TABS)
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            text = e.read(e.triage)
            for section in ("## movie", "## show", "## manga", "## book", "## game"):
                self.assertIn(section, text)
            self.assertRegex(text, r"movie\s+-> media/Tab media inbox\.md \(MOVIES\)")
            from triage import parse
            _s, items, _w = parse(text, e.categories)
            self.assertEqual({it.url.split("/")[2]: it.category for it in items if "imdb" not in it.url},
                             {"myanimelist.net": "manga", "store.steampowered.com": "game"})
            self.assertEqual(sorted(it.category for it in items if "imdb" in it.url), ["movie", "show"])

            r = e.run("apply")
            self.assertEqual(r.returncode, 0, r.stderr)
            inbox = e.read(e.vault, "media", "Tab media inbox.md")
            self.assertIn("## MOVIES\n- [Dune: Part Two (2024)](https://www.imdb.com/title/tt15239678/)\n", inbox)
            self.assertIn("## SHOWS\n- [Frieren: Beyond Journey's End (2023)](https://www.imdb.com/title/tt22248376/)\n", inbox)
            self.assertIn("## BOOKS\n\n### Manga\n- [Berserk](https://myanimelist.net/manga/2/Berserk)\n", inbox)
            self.assertIn("## GAMES\n- [Hollow Knight](https://store.steampowered.com/app/367520/Hollow_Knight/)\n", inbox)
            # Media tabs close like any other routed tab.
            self.assertEqual(len(e.read(e.bin, "close.log").split()), 4)

    def test_bad_category_config_stops_with_a_clear_error(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [])
            cfg = e.config()
            cfg["categories"]["movie"]["send"][0]["type"] = "letterboxd"
            e.save_config(cfg)
            r = e.run("collect")
            self.assertEqual(r.returncode, 1)
            self.assertIn('categories["movie"].send[0]: type must be one of', r.stderr)

    def test_minimal_config_uses_default_categories(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [(1, "Essay", "https://x.substack.com/p/e")])
            e.save_config({"vault_path": e.vault, "triage_file": e.triage,
                           "ledger": os.path.join(d, "ledger.db"),
                           "category_rules": [{"category": "read", "domains": ["substack.com"]}]})
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("## read\n- [Essay](https://x.substack.com/p/e)", e.read(e.triage))
            out = e.run("status").stdout
            self.assertIn("read     -> GoodLinks", out)
            self.assertIn("skip     -> nowhere (never shown again)  (tabs stay open)", out)


class HostileTitleE2E(unittest.TestCase):
    """Page titles are attacker-controlled. A title containing backslash
    sequences or Unicode line separators must stay one opaque value: it may
    not split its record and smuggle in a URL, or swallow later tabs."""

    HOSTILE = [
        (1, "Evil \\nhttps://evil.example/injected", "https://ok.example/a/1"),
        (1, "Sep \u2028 https://evil.example/2 \u2029 x", "https://ok.example/a/2"),
        (1, "Stop \\c here", "https://ok.example/a/3"),
    ]

    def test_titles_cannot_add_or_drop_tabs(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, self.HOSTILE)
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            from triage import parse
            _s, items, _w = parse(e.read(e.triage), e.categories)
            self.assertEqual(sorted(it.url for it in items),
                             ["https://ok.example/a/1", "https://ok.example/a/2", "https://ok.example/a/3"])
            self.assertNotIn("](https://evil", e.read(e.triage))


if __name__ == "__main__":
    unittest.main()
