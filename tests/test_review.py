"""Archive verification, occurrence identity, and fail-closed cleanup policy."""

import copy
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
from datetime import datetime

import helpers
import cleanup
import core
import review
import route
from test_e2e import Env
from triage import Item

A = "https://example.org/page?id=7#A"
C = "https://example.org/page?id=7#C"
KEEP = "https://example.org/keep"


class ReviewTests(unittest.TestCase):
    def test_manifest_preserves_occurrences_without_creating_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"Test": [("A", A), ("Duplicate", A), ("C", C)]})
            before = Path(d, "SafariTabs.db").read_bytes()
            result = e.run("review")
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads(result.stdout)
            self.assertEqual([t["url"] for t in manifest["items"]], [A, A, C])
            self.assertEqual(len({t["occurrence_id"] for t in manifest["items"]}), 3)
            self.assertTrue(all(not t["closure_approved"] and t["live_target"] is None for t in manifest["items"]))
            self.assertFalse(manifest["closure_authorized"])
            self.assertFalse(Path(d, "ledger.db").exists())
            self.assertFalse(Path(e.open_log).exists())
            self.assertEqual(Path(d, "SafariTabs.db").read_bytes(), before)

    def test_legacy_ledger_is_read_only_and_fragment_matches_are_exact(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"Test": [("A", A), ("Duplicate", A), ("C", C)]})
            path = Path(d, "ledger.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE routed (url_key TEXT PRIMARY KEY, url TEXT, category TEXT)")
            conn.execute("INSERT INTO routed VALUES (?, ?, 'note')", (core.url_key(A), A))
            conn.commit()
            conn.close()
            Path(e.vault, "Tab inbox.md").write_text(f"- [A]({A})\n- [C]({C})\n")
            before = path.read_bytes()
            result = e.run("review")
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = json.loads(result.stdout)["items"]
            self.assertEqual([r["archive_verified"] for r in rows], [True, True, False])
            self.assertEqual(path.read_bytes(), before)

    def test_goodlinks_request_is_pending_and_file_deletion_revokes_verification(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"to read": [("Read", "https://blog.example.org/article")],
                                   "keebs": [("A", A)]})
            self.assertEqual(e.run("collect").returncode, 0)
            applied = e.run("apply")
            self.assertEqual(applied.returncode, 0, applied.stderr)
            rows = {r["category"]: r for r in json.loads(e.run("review").stdout)["items"]}
            self.assertFalse(rows["read"]["archive_verified"])
            self.assertIn("does not confirm storage", rows["read"]["destinations"][0]["reason"])
            self.assertTrue(rows["group-notes"]["archive_verified"])
            Path(e.vault, "keyboards", "Keebs tabs.md").unlink()
            rows = {r["category"]: r for r in json.loads(e.run("review").stdout)["items"]}
            self.assertFalse(rows["group-notes"]["archive_verified"])

    def test_all_destinations_must_verify_and_bookmark_artifact_is_recorded(self):
        with tempfile.TemporaryDirectory() as d:
            url = "https://www.rei.com/"
            e = Env(d, [], groups={"Test": [("REI", url)]})
            self.assertEqual(e.run("collect").returncode, 0)
            self.assertEqual(e.run("apply").returncode, 0)
            row = json.loads(e.run("review").stdout)["items"][0]
            self.assertTrue(row["archive_verified"])
            self.assertEqual(len(row["destinations"]), 2)
            artifact = next(x for x in row["destinations"] if x["type"] == "safari_bookmarks")
            Path(artifact["path"]).unlink()
            row = json.loads(e.run("review").stdout)["items"][0]
            self.assertFalse(row["archive_verified"])

    def test_bad_file_write_is_not_recorded_as_routed(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [])
            path = Path(e.vault, "Tab inbox.md")
            path.write_text("An unrelated link\n")
            ledger = route.Ledger(str(Path(d, "ledger.db")))
            try:
                with mock.patch.object(route.dest, "write_list", return_value=str(path)):
                    result = route.route_batch({"note": [Item("A", A, "note")]},
                                               e.config()["categories"], e.config(), 0, ledger, datetime.now(), False)
                self.assertEqual(result["routed_items"], [])
                self.assertEqual(len(result["failed"]), 1)
                self.assertIsNone(ledger.category_of(A))
            finally:
                ledger.close()

    def test_media_dedupe_cannot_certify_a_different_fragment(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [])
            path = Path(e.vault, "media", "Tab media inbox.md")
            path.write_text(f"## MOVIES\n- [A]({A})\n")
            ledger = route.Ledger(str(Path(d, "ledger.db")))
            try:
                result = route.route_batch({"movie": [Item("C", C, "movie")]},
                                           e.config()["categories"], e.config(), 0, ledger, datetime.now(), False)
                self.assertEqual(result["routed_items"], [])
                self.assertEqual(len(result["failed"]), 1)
                self.assertIsNone(ledger.category_of(C))
            finally:
                ledger.close()

    def test_review_refuses_to_overwrite_inputs_or_existing_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"Test": [("A", A)]})
            before = Path(e.rules).read_bytes()
            self.assertEqual(e.run("review", "--output", e.rules).returncode, 1)
            self.assertEqual(Path(e.rules).read_bytes(), before)
            output = Path(d, "review.json")
            self.assertEqual(e.run("review", "--output", str(output)).returncode, 0)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_legacy_config_cannot_enable_unattended_closure(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [(1, "Q&A", "https://stackoverflow.com/questions/9/x")])
            cfg = e.config()
            cfg["close_tabs"] = True
            e.save_config(cfg)
            self.assertEqual(e.run("auto").returncode, 0)
            self.assertEqual(e.run("apply").returncode, 0)
            self.assertFalse(Path(e.bin, "close.log").exists())
            self.assertFalse(Path(e.bin, "safari-review.log").exists())

    def test_noninteractive_close_flag_fails_before_sending(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [(1, "A", "https://stackoverflow.com/questions/9/x")])
            self.assertEqual(e.run("collect").returncode, 0)
            before = Path(e.triage).read_bytes()
            result = e.run("apply", "--close-tabs")
            self.assertEqual(result.returncode, 1)
            self.assertIn("interactive terminal", result.stderr)
            self.assertEqual(Path(e.triage).read_bytes(), before)
            self.assertFalse(Path(e.open_log).exists())

    def test_group_count_retains_duplicates_and_keep_domains(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"keebs": [("A", A), ("Duplicate", A)]})
            self.assertEqual(e.run("collect").returncode, 0)
            self.assertEqual(e.run("apply").returncode, 0)
            cfg = e.config()
            cfg["close_tabs_keep_domains"] = ["example.org"]
            e.save_config(cfg)
            rows = json.loads(e.run("review").stdout)["items"]
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(r["archive_verified"] for r in rows))
            self.assertTrue(all(not r["eligible_for_review"] for r in rows))
            self.assertIn("2 of 2 archive links verified", e.run("groups").stdout)


class ClosureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.e = Env(self.temp.name, [])
        self.cfg = self.e.config()
        self.note = Path(self.e.vault, "Tab inbox.md")
        self.note.write_text(f"- [A]({A})\n- [C]({C})\n")
        self.items = [Item("A", A, "note"), Item("C", C, "note")]
        ledger = route.Ledger(self.cfg["ledger"])
        for item in self.items:
            ledger.record(item.url, item.title, item.category)
            # Archives preserve both variants despite the old ledger key.
            ledger.record_artifacts(item.url, item.category, [])
        ledger.close()
        self.state = {"window_id": 10, "tabs": [{"title": "A", "url": A},
                                              {"title": "KEEP", "url": KEEP},
                                              {"title": "C", "url": C}]}
        self.calls = []
        self.messages = []

    def runner(self, action, payload=None):
        self.calls.append((action, copy.deepcopy(payload)))
        if action == "query":
            return copy.deepcopy(self.state)
        self.assertEqual(payload["inventory"], self.state)
        del self.state["tabs"][payload["index"]]
        return {"status": "closed", "inventory": copy.deepcopy(self.state)}

    def run_close(self, answers, runner=None, held=()):
        self.last_result = cleanup.close_reviewed(self.items, self.cfg, helpers.REPO, held_keys=held,
                                                 ask=answers, say=self.messages.append, runner=runner or self.runner)
        return self.last_result.closed

    def test_only_explicitly_approved_tab_closes_and_approval_is_recorded(self):
        answers = iter(["close", "keep"])
        self.assertEqual(self.run_close(lambda _: next(answers)), 1)
        self.assertEqual([t["url"] for t in self.state["tabs"]], [KEEP, C])
        conn = sqlite3.connect(self.cfg["ledger"])
        try:
            rows = conn.execute("SELECT url, outcome FROM closure_reviews").fetchall()
        finally:
            conn.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], A)
        self.assertEqual(json.loads(rows[0][1])["status"], "verified_closed")

    def test_keep_stop_and_invalid_answers_do_not_close(self):
        for answers in (["keep", "stop"], ["yes", "anything"]):
            choices = iter(answers)
            self.assertEqual(self.run_close(lambda _: next(choices)), 0)
        self.assertFalse(any(c[0] == "close" for c in self.calls))

    def test_duplicates_and_last_tab_stay_open(self):
        self.state["tabs"] = [{"title": "A", "url": A}, {"title": "Duplicate", "url": A}]
        ask = mock.Mock(side_effect=AssertionError("must not ask"))
        self.assertEqual(self.run_close(ask), 0)
        self.state["tabs"] = [{"title": "A", "url": A}]
        self.assertEqual(self.run_close(ask), 0)
        ask.assert_not_called()

    def test_missing_archive_or_held_item_stays_open(self):
        ask = mock.Mock(side_effect=AssertionError("must not ask"))
        self.assertEqual(self.run_close(ask, held={core.url_key(A)}), 0)
        self.assertEqual(self.calls, [])
        self.note.unlink()
        self.assertEqual(self.run_close(ask), 0)
        ask.assert_not_called()

    def test_goodlinks_acceptance_never_prompts_for_closure(self):
        ledger = route.Ledger(self.cfg["ledger"])
        try:
            for item in self.items:
                item.category = "read"
                ledger.record(item.url, item.title, "read")
                ledger.record_artifacts(item.url, "read", [])
        finally:
            ledger.close()
        ask = mock.Mock(side_effect=AssertionError("must not ask"))
        self.assertEqual(self.run_close(ask), 0)
        ask.assert_not_called()

    def test_category_and_domain_keep_policies_do_not_query_safari(self):
        self.cfg["categories"]["note"]["close_tab"] = False
        ask = mock.Mock(side_effect=AssertionError("must not ask"))
        self.assertEqual(self.run_close(ask), 0)
        self.assertEqual(self.calls, [])
        self.cfg["categories"]["note"]["close_tab"] = True
        self.cfg["close_tabs_keep_domains"] = ["example.org"]
        self.assertEqual(self.run_close(ask), 0)
        self.assertEqual(self.calls, [])

    def test_destination_changed_during_approval_stops(self):
        def answer(_):
            self.note.unlink()
            return "close"
        self.assertEqual(self.run_close(answer), 0)
        self.assertTrue(self.last_result.incomplete)
        self.assertEqual([c[0] for c in self.calls], ["query"])

    def test_changed_or_uncertain_result_stops_without_next_close(self):
        for status in ("changed", "uncertain"):
            self.calls = []
            def runner(action, payload=None):
                self.calls.append(action)
                return self.state if action == "query" else {"status": status}
            self.assertEqual(self.run_close(lambda _: "close", runner), 0)
            self.assertTrue(self.last_result.incomplete)
            self.assertEqual(self.calls, ["query", "close"])

    def test_timeout_is_not_retried_and_audit_keeps_unknown_outcome(self):
        def runner(action, payload=None):
            self.calls.append(action)
            if action == "query":
                return self.state
            raise cleanup.SafariError("timeout")
        self.assertEqual(self.run_close(lambda _: "close", runner), 0)
        self.assertEqual(self.calls, ["query", "close"])
        conn = sqlite3.connect(self.cfg["ledger"])
        try:
            self.assertEqual(conn.execute("SELECT outcome FROM closure_reviews").fetchone()[0],
                             "approved; outcome unknown")
        finally:
            conn.close()
