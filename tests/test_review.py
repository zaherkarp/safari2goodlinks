"""Archive verification, owner attestation and read-only occurrence review."""

import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
from datetime import datetime

import helpers
import core
import review
import route
from test_e2e import Env
from triage import Item

A = "https://example.org/page?id=7#A"
C = "https://example.org/page?id=7#C"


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

    def test_media_fragment_variants_are_saved_once_and_do_not_retry(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [])
            path = Path(e.vault, "media", "Tab media inbox.md")
            path.write_text(f"## MOVIES\n- [A]({A})\n")
            ledger = route.Ledger(str(Path(d, "ledger.db")))
            try:
                result = route.route_batch({"movie": [Item("C", C, "movie")]},
                                           e.config()["categories"], e.config(), 0, ledger, datetime.now(), False)
                self.assertEqual(result["failed"], [])
                self.assertEqual(len(result["routed_items"]), 1)
                self.assertEqual(ledger.category_of(C), "movie")
                self.assertIn(f"]({A})", path.read_text())
                self.assertIn(f"]({C})", path.read_text())
                result = route.route_batch({"movie": [Item("C", C, "movie")]},
                                           e.config()["categories"], e.config(), 0, ledger, datetime.now(), False)
                self.assertEqual(result["failed"], [])
                self.assertEqual(path.read_text().count(f"]({A})"), 1)
                self.assertEqual(path.read_text().count(f"]({C})"), 1)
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

    def test_removed_close_flag_is_rejected_before_sending(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [(1, "A", "https://stackoverflow.com/questions/9/x")])
            self.assertEqual(e.run("collect").returncode, 0)
            before = Path(e.triage).read_bytes()
            result = e.run("apply", "--close-tabs")
            self.assertEqual(result.returncode, 2)
            self.assertIn("unrecognized arguments: --close-tabs", result.stderr)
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

    def attestation_env(self, d, mixed=False):
        old, later, other = ("https://example.org/old", "https://example.org/later", "https://example.org/other")
        e = Env(d, [], groups={"to read": [("Old", old), ("Later", later), ("Other", other)]})
        cfg = e.config()
        cfg["categories"]["other-read"] = {"send": [{"type": "goodlinks"}]}
        if mixed:
            cfg["categories"]["read"]["send"].append({"type": "list", "file": "Read receipts.md"})
        cfg["categories"]["read"]["archive_attestation"] = {
            "by": "owner", "at": "2026-12-01T12:00:00Z",
            "routed_through": "2026-11-30T23:59:59Z", "note": "I accept these GoodLinks save requests."}
        e.save_config(cfg)
        ledger = route.Ledger(cfg["ledger"])
        try:
            for url, category, at in ((old, "read", "2026-11-29T12:00:00+00:00"),
                                      (later, "read", "2026-12-01T01:00:00+00:00"),
                                      (other, "other-read", "2026-11-29T12:00:00+00:00")):
                ledger.record(url, url, category)
                ledger.conn.execute("UPDATE routed SET routed_at = ? WHERE url = ?", (at, url))
        finally:
            ledger.close()
        return e, cfg, old, later, other

    def test_owner_attestation_is_separate_bounded_and_read_only(self):
        with tempfile.TemporaryDirectory() as d:
            e, cfg, old, later, other = self.attestation_env(d)
            before = Path(cfg["ledger"]).read_bytes()
            result = e.run("review")
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = {r["url"]: r for r in json.loads(result.stdout)["items"]}
            self.assertEqual(rows[old]["status"], "attested")
            self.assertFalse(rows[old]["archive_verified"])
            self.assertTrue(rows[old]["archive_attested"])
            evidence = rows[old]["destinations"][0]
            self.assertFalse(evidence["verified"])
            self.assertEqual(evidence["attestation"], cfg["categories"]["read"]["archive_attestation"])
            self.assertIn("not independently confirmed", evidence["reason"])
            self.assertEqual(rows[later]["status"], "pending")
            self.assertEqual(rows[other]["status"], "pending")
            self.assertIn("0 of 3 archive links verified; 1 attested, 0 legacy, 2 pending", e.run("groups").stdout)
            self.assertEqual(Path(cfg["ledger"]).read_bytes(), before)
            self.assertFalse(Path(e.open_log).exists())

    def test_attestation_cannot_replace_missing_file_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            e, cfg, old, _, _ = self.attestation_env(d, mixed=True)
            rows = {r["url"]: r for r in json.loads(e.run("review").stdout)["items"]}
            self.assertTrue(rows[old]["destinations"][0].get("attested", False))
            self.assertEqual(rows[old]["status"], "pending")
            self.assertFalse(rows[old]["archive_attested"])
            Path(e.vault, "Read receipts.md").write_text(f"- [Old]({old})\n")
            rows = {r["url"]: r for r in json.loads(e.run("review").stdout)["items"]}
            self.assertEqual(rows[old]["status"], "attested")
            self.assertFalse(rows[old]["archive_verified"])

    def test_invalid_attestation_stays_pending_with_reason(self):
        with tempfile.TemporaryDirectory() as d:
            e, cfg, old, _, _ = self.attestation_env(d)
            for field, value in (("by", ""), ("note", ""), ("at", "not-a-date"),
                                 ("routed_through", "2026-12-02T00:00:00Z")):
                with self.subTest(field=field):
                    changed = copy.deepcopy(cfg)
                    changed["categories"]["read"]["archive_attestation"][field] = value
                    e.save_config(changed)
                    result = e.run("review")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    rows = {r["url"]: r for r in json.loads(result.stdout)["items"]}
                    self.assertEqual(rows[old]["status"], "pending")
                    self.assertIn("Invalid owner attestation", rows[old]["destinations"][0]["reason"])

    def test_groups_explains_verification_after_media_inbox_is_cleared(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"Test": [("Movie", "https://www.imdb.com/title/tt1/")]})
            self.assertEqual(e.run("collect").returncode, 0)
            self.assertEqual(e.run("apply").returncode, 0)
            Path(e.vault, "media", "Tab media inbox.md").write_text("## MOVIES\n")
            result = e.run("groups")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("0 of 1 archive links verified", result.stdout)
            self.assertIn("Clearing media inbox lines after enrich makes those tabs pending again", result.stdout)

    def test_group_duplicates_verify_only_in_known_destination_files(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"First": [("A", A)], "Second": [("A again", A)]})
            cfg = e.config()
            cfg["group_map"] = {"First": {"note": "First.md"}, "Second": {"note": "Second.md"}}
            e.save_config(cfg)
            first = Path(e.vault, "First.md")
            first.write_text(f"- [A]({A})\n")
            Path(e.vault, "Second.md").write_text(f"- [Different fragment]({C})\n")
            Path(e.vault, "Unconfigured.md").write_text(f"- [Not an allowed destination]({A})\n")
            ledger = route.Ledger(cfg["ledger"])
            ledger.record(A, "A", "group-notes")
            ledger.close()
            before = Path(cfg["ledger"]).read_bytes()
            rows = json.loads(e.run("review").stdout)["items"]
            self.assertTrue(all(r["archive_verified"] for r in rows))
            self.assertEqual({r["destinations"][0]["path"] for r in rows}, {str(first)})
            first.write_text("# Link removed\n")
            rows = json.loads(e.run("review").stdout)["items"]
            self.assertTrue(all(r["status"] == "pending" for r in rows))
            self.assertEqual(Path(cfg["ledger"]).read_bytes(), before)

    def test_group_note_candidates_use_collection_key_but_match_exact_link(self):
        with tempfile.TemporaryDirectory() as d:
            url = "https://example.org/tool#"
            e = Env(d, [], groups={"First": [("Tool", url)], "Second": [("Tool", url[:-1])]})
            cfg = e.config()
            cfg["group_map"] = {"First": {"note": "First.md"}, "Second": {"note": "Second.md"}}
            e.save_config(cfg)
            Path(e.vault, "First.md").write_text("# No link\n")
            second = Path(e.vault, "Second.md")
            second.write_text(f"- [Tool]({url})\n")
            ledger = route.Ledger(cfg["ledger"])
            ledger.record(url, "Tool", "group-notes")
            ledger.close()
            rows = json.loads(e.run("review").stdout)["items"]
            self.assertTrue(rows[0]["archive_verified"])
            self.assertEqual(rows[0]["destinations"][0]["path"], str(second))
            self.assertFalse(rows[1]["archive_verified"])
            second.write_text(f"- [Different full URL]({url[:-1]})\n")
            rows = json.loads(e.run("review").stdout)["items"]
            self.assertFalse(rows[0]["archive_verified"])

    def test_rerecording_merges_recorded_artifact_paths(self):
        with tempfile.TemporaryDirectory() as d:
            e = Env(d, [], groups={"Review": [("A", A)]})
            cfg = e.config()
            cfg["group_map"] = {"Review": {"note": "Current.md"}}
            e.save_config(cfg)
            earlier = Path(e.vault, "Earlier.md")
            earlier.write_text(f"- [A]({A})\n")
            latest = Path(e.vault, "Latest.md")
            old_artifact = {"index": 0, "spec": {"type": "list", "file": "Earlier.md"}, "path": str(earlier)}
            new_artifact = {"index": 0, "spec": {"type": "group_list"}, "path": str(latest)}
            ledger = route.Ledger(cfg["ledger"])
            try:
                ledger.record(A, "A", "group-notes")
                ledger.record_artifacts(A, "group-notes", [old_artifact])
                ledger.record_artifacts(A, "group-notes", [new_artifact])
                ledger.record_artifacts(A, "group-notes", [new_artifact])
                saved = json.loads(ledger.conn.execute("SELECT artifacts FROM archives WHERE url = ?", (A,)).fetchone()[0])
                self.assertEqual({a["path"] for a in saved}, {str(earlier), str(latest)})
                self.assertEqual(len(saved), 2)
            finally:
                ledger.close()
            row = json.loads(e.run("review").stdout)["items"][0]
            self.assertTrue(row["archive_verified"])
            self.assertEqual(row["destinations"][0]["type"], "list")
            self.assertEqual(row["destinations"][0]["path"], str(earlier))

    def test_legacy_bookmarks_have_separate_count_without_directory_search(self):
        with tempfile.TemporaryDirectory() as d:
            url = "https://example.org/"
            e = Env(d, [], groups={"Bookmarks": [("Home", url)]})
            cfg = e.config()
            inbox = Path(e.vault, "bookmarks", "Bookmarks inbox.md")
            inbox.write_text(f"- [Home]({url})\n")
            Path(e.downloads, "tab-triage-bookmarks-2026-11-29-1200.html").write_text(f'<a href="{url}">Home</a>')
            ledger = route.Ledger(cfg["ledger"])
            ledger.record(url, "Home", "bookmark")
            ledger.close()
            before = Path(cfg["ledger"]).read_bytes()
            row = json.loads(e.run("review").stdout)["items"][0]
            self.assertEqual(row["status"], "legacy")
            self.assertTrue(row["archive_legacy"])
            self.assertFalse(row["archive_verified"])
            self.assertFalse(row["eligible_for_review"])
            self.assertIn("Legacy bookmark route: no artifact recorded", row["destinations"][0]["reason"])
            self.assertNotIn("path", row["destinations"][0])
            self.assertTrue(row["destinations"][1]["verified"])
            self.assertIn("1 legacy, 0 pending", e.run("groups").stdout)
            inbox.write_text("# Link removed\n")
            row = json.loads(e.run("review").stdout)["items"][0]
            self.assertEqual(row["status"], "pending")
            self.assertEqual(Path(cfg["ledger"]).read_bytes(), before)
