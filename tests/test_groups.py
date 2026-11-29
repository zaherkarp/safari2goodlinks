"""Tab Group mapping, the "check" dead-letter section, group notes, and lint."""

from __future__ import annotations

import os
import tempfile
import unittest

import helpers  # noqa: F401  (puts lib/ on sys.path)
import groups
from classify import Guess
from test_e2e import Env
from triage import parse_full

MAP = {
    "to read": {"category": "read", "strict": True},
    "to watch": {"category": ["movie", "show", "read"], "strict": True},
    "loose": {"category": "note"},                       # not strict
    "keebs": {"note": "keyboards/Keebs tabs.md"},
    "bags and containers": {"note": "gear/Bags tabs.md"},
}
NONE = Guess("unsorted", "no rule matched")


class DecideTests(unittest.TestCase):
    def setUp(self):
        self.g = groups.GroupMap(MAP)

    def d(self, group, guess=NONE):
        return self.g.decide(["window", f"tg/{group}"] if group else ["window"], guess)

    def test_no_group_or_unmapped_group_is_left_to_url_rules(self):
        self.assertIsNone(self.d(None))
        self.assertIsNone(self.d("phone-dump"))
        self.assertEqual(self.g.unmapped, {"phone-dump"})

    def test_strict_single_category(self):
        self.assertEqual(self.d("to-read").category, "read")                      # no rule: group decides
        agree = self.d("to-read", Guess("read", "paper", auto=True))
        self.assertEqual((agree.category, agree.auto), ("read", True))           # auto survives agreement
        bad = self.d("to-read", Guess("bookmark", "shop (place, not thing)"))
        self.assertEqual((bad.category, bad.looks_like), ("check", "bookmark"))
        self.assertIn('group "to read" says read', bad.why)

    def test_strict_list_lets_url_choose_and_holds_unknowns(self):
        self.assertEqual(self.d("to-watch", Guess("movie", "film page")).category, "movie")
        self.assertEqual(self.d("to-watch", Guess("read", "video to watch")).category, "read")
        unknown = self.d("to-watch")
        self.assertEqual((unknown.category, unknown.looks_like), ("check", "unknown"))
        self.assertEqual(self.d("to-watch", Guess("manga", "manga page")).category, "check")

    def test_non_strict_group_always_wins(self):
        self.assertEqual(self.d("loose", Guess("read", "paper")).category, "note")

    def test_note_groups_and_skip_conflict(self):
        self.assertEqual(self.d("keebs", Guess("bookmark", "shop")).category, "group-notes")
        login = self.d("keebs", Guess("skip", "login, account or checkout page"))
        self.assertEqual((login.category, login.looks_like), ("check", "skip"))

    def test_matching_is_normalized_and_allows_a_unique_prefix(self):
        self.assertEqual(self.d("bags-and-containers-for-travel").category, "group-notes")
        self.assertEqual(self.g.note_for(["tg/bags-and-containers-for-travel"]),
                         ("bags and containers", "gear/Bags tabs.md"))
        self.assertEqual(groups.GroupMap({"Bags and containers...": {"note": "x.md"}})
                         .note_for(["tg/bags-and-containers"]), ("Bags and containers...", "x.md"))

    def test_unmatched_entries_for_lint(self):
        self.d("to-read")
        self.assertIn("keebs", self.g.unmatched_entries())
        self.assertNotIn("to read", self.g.unmatched_entries())

    def test_validate(self):
        cats = ("read", "movie", "show", "note", "group-notes", "skip")
        self.assertEqual(groups.validate(MAP, cats), [])
        bad = {"a": {"category": "nope"}, "b": {"note": "x.txt"}, "c": {}, "d": {"note": "x.md", "category": "read"}}
        self.assertEqual(len(groups.validate(bad, cats)), 4)


TABS = [
    (1, "Loose essay", "https://x.substack.com/p/loose"),
]
GROUPS = {
    "to manga": [("Berserk | Manga - MyAnimeList.net", "https://myanimelist.net/manga/2/Berserk"),
                 ("Some video - YouTube", "https://www.youtube.com/watch?v=abc")],
    "to watch": [("Dune: Part Two (2024) - IMDb", "https://www.imdb.com/title/tt15239678/"),
                 ("Mystery page", "https://unknown.example/thing")],
    "keebs": [("Keychron shop", "https://www.keychron.com/products/q1"),
              ("Sign in", "https://geekhack.org/login")],
    "phone dump": [("Random", "https://random.example/a/b")],
}


class GroupsE2E(unittest.TestCase):
    def env(self, d):
        e = Env(d, TABS, groups=GROUPS)
        cfg = e.config()
        cfg["group_map"] = {
            "to manga": {"category": "manga", "strict": True},
            "to watch": {"category": ["movie", "show", "read"], "strict": True},
            "keebs": {"note": "keyboards/Keebs tabs.md"},
            "design": {"note": "tabs/Design tabs.md"},
        }
        e.save_config(cfg)
        return e

    def test_collect_holds_misfiled_tabs_and_apply_writes_group_notes(self):
        with tempfile.TemporaryDirectory() as d:
            e = self.env(d)
            r = e.run("collect")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Held in check:       3", r.stderr)
            self.assertIn("Groups with no group_map entry (guessed by URL): phone-dump", r.stderr)
            self.assertIn("group_map entries that matched no tab this run: design", r.stderr)

            text = e.read(e.triage)
            self.assertLess(text.index("## unsorted"), text.index("## check"))
            self.assertRegex(text, r"check\s+-> held: the tab\'s Tab Group and its URL disagree")
            _s, items, _w, _sent = parse_full(text, e.categories)
            by = {it.url: it for it in items}
            self.assertEqual(by["https://myanimelist.net/manga/2/Berserk"].category, "manga")
            yt = by["https://www.youtube.com/watch?v=abc"]
            self.assertEqual(yt.category, "check")
            self.assertIn("looks-like:read", yt.tags)
            self.assertEqual(by["https://www.imdb.com/title/tt15239678/"].category, "movie")
            self.assertEqual(by["https://unknown.example/thing"].category, "check")
            self.assertEqual(by["https://www.keychron.com/products/q1"].category, "group-notes")
            self.assertEqual(by["https://geekhack.org/login"].category, "check")
            self.assertEqual(by["https://random.example/a/b"].category, "unsorted")

            # Move the YouTube line out of check into read, then apply.
            line = next(l for l in text.splitlines() if "youtube.com/watch" in l)
            text = text.replace(line + "\n", "").replace("## read\n", "## read\n" + line + "\n")
            with open(e.triage, "w") as f:
                f.write(text)
            r = e.run("apply")
            self.assertEqual(r.returncode, 0, r.stderr)

            note = e.read(e.vault, "keyboards", "Keebs tabs.md")
            self.assertTrue(note.startswith("# Keebs tabs\n\nLinks saved from the Safari Tab Group \"keebs\""))
            self.assertIn("- [Keychron shop](https://www.keychron.com/products/q1)\n", note)
            self.assertNotIn("geekhack", note)                      # held in check, not written
            gl = e.read(e.open_log)
            self.assertIn("youtube.com", gl)
            self.assertNotIn("looks-like", gl)                      # explanation tag never sent

            left = e.read(e.triage)
            _s, items, _w, _sent = parse_full(left, e.categories)
            self.assertEqual(sorted(it.category for it in items), ["check", "check", "unsorted"])  # loose substack tab went to read

            # Held lines survive the next collect.
            self.assertEqual(e.run("collect").returncode, 0)
            self.assertEqual(e.read(e.triage).count("geekhack.org/login"), 1)

    def test_lint_flags_lines_moved_to_the_wrong_section(self):
        with tempfile.TemporaryDirectory() as d:
            e = self.env(d)
            e.run("collect")
            text = e.read(e.triage)
            line = next(l for l in text.splitlines() if "myanimelist.net/manga" in l)
            text = text.replace(line + "\n", "").replace("## bookmark\n", "## bookmark\n" + line + "\n")
            # A loose tab put into group-notes has no group to file it under.
            loose = next(l for l in text.splitlines() if "substack.com/p/loose" in l)
            text = text.replace(loose + "\n", "").replace("## group-notes\n", "## group-notes\n" + loose + "\n")
            with open(e.triage, "w") as f:
                f.write(text)
            r = e.run("lint")
            self.assertEqual(r.returncode, 1)
            self.assertIn('filed as bookmark; group "to manga"', r.stderr)
            self.assertIn("its Tab Group has no note in group_map", r.stderr)
            r = e.run("apply", "--dry-run")
            self.assertIn("Possible mistakes (2)", r.stderr)

    def test_learning_ignores_group_notes(self):
        with tempfile.TemporaryDirectory() as d:
            e = self.env(d)
            import route, learn
            led = route.Ledger(os.path.join(d, "ledger.db"))
            for i in range(4):
                led.remember_guess(f"https://github.com/x/{i}", "group-notes", 'group "keebs"')
                led.record_decision(f"https://github.com/x/{i}", "group-notes")
            led.commit()
            self.assertEqual(learn.learned_rules(led.conn), [])
            led.close()


if __name__ == "__main__":
    unittest.main()
