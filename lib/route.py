"""Routing triaged tabs to their destinations, and the ledger of what
was already routed.

Which destinations a category uses comes from "categories" in rules.json;
the writers themselves live in destinations.py. This module decides the
order, handles failures per item or per category, and records results.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone

import core
import destinations as dest
from review import FileVerifier
from core import site_of, url_key
from groups import LOOKS_LIKE, GroupMap


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------

class Ledger:
    """SQLite state for tab-triage (default ~/.tab-triage/ledger.db).

    Tables:
      routed     every URL already routed, keyed by url_key(). collect
                 hides these, so a tab that stays open for weeks is only
                 triaged once. INSERT OR REPLACE lets a later run (with
                 --include-seen) change the category.
      guesses    the tool's guess for each tab waiting in the triage file,
                 so apply can tell what Z changed. Deleted once routed.
      decisions  one row per tab Z routed: site, guess, final category.
                 learn.py derives learned rules and statistics from it.
      runs       one row per collect: how many tabs were classified and
                 how many no rule could place. Feeds `status` advice.
      archives   exact source URLs and destination artifact paths. These
                 are evidence locations, rechecked instead of trusted.
      closure_reviews  exact per-tab approvals and observed outcomes.
    """

    def __init__(self, path: str):
        self.path = os.path.expanduser(path)
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS routed (
                url_key   TEXT PRIMARY KEY,
                url       TEXT NOT NULL,
                title     TEXT,
                category  TEXT NOT NULL,
                routed_at TEXT NOT NULL
            )
            """
        )
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS guesses (
                url_key TEXT PRIMARY KEY,
                site    TEXT NOT NULL,
                guess   TEXT NOT NULL,
                why     TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS decisions (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                url_key  TEXT NOT NULL,
                site     TEXT NOT NULL,
                guessed  TEXT NOT NULL,
                why      TEXT NOT NULL,
                final    TEXT NOT NULL,
                at       TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS decisions_site ON decisions(site);
            CREATE TABLE IF NOT EXISTS runs (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                at          TEXT NOT NULL,
                kind        TEXT NOT NULL,
                total       INTEGER NOT NULL,
                unsorted    INTEGER NOT NULL,
                auto_routed INTEGER NOT NULL,
                labeled     INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS archives (
                url TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                artifacts TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS closure_reviews (
                id TEXT PRIMARY KEY,
                approved_at TEXT NOT NULL,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                inventory TEXT NOT NULL,
                evidence TEXT NOT NULL,
                outcome TEXT NOT NULL
            );
            """
        )

    def seen(self, url: str) -> bool:
        cur = self.conn.execute("SELECT 1 FROM routed WHERE url_key = ?", (url_key(url),))
        return cur.fetchone() is not None

    def category_of(self, url: str):
        """The category a URL was routed to, or None if it never was."""
        row = self.conn.execute("SELECT category FROM routed WHERE url_key = ?", (url_key(url),)).fetchone()
        return row[0] if row else None

    def record(self, url: str, title: str, category: str):
        self.conn.execute(
            "INSERT OR REPLACE INTO routed (url_key, url, title, category, routed_at) VALUES (?, ?, ?, ?, ?)",
            (url_key(url), url, title, category, datetime.now(timezone.utc).isoformat()),
        )

    def record_artifacts(self, url, category, artifacts):
        self.conn.execute(
            "INSERT OR REPLACE INTO archives (url, category, artifacts, recorded_at) VALUES (?, ?, ?, ?)",
            (url, category, json.dumps(artifacts), datetime.now(timezone.utc).isoformat()),
        )

    def approve_closure(self, tab, inventory, evidence):
        review_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO closure_reviews VALUES (?, ?, ?, ?, ?, ?, ?)",
            (review_id, datetime.now(timezone.utc).isoformat(), tab["url"], tab["title"],
             json.dumps(inventory), json.dumps(evidence), "approved; outcome unknown"),
        )
        self.commit()  # Persist the exact approval before asking Safari.
        return review_id

    def finish_closure(self, review_id, outcome):
        self.conn.execute("UPDATE closure_reviews SET outcome = ? WHERE id = ?", (outcome, review_id))
        self.commit()

    # -- guesses / decisions (learning) ------------------------------------

    def remember_guess(self, url: str, guess: str, why: str):
        """Store the guess for a tab entering the triage file. Keeps an
        existing guess, because a tab carried over from an earlier collect
        was first judged then."""
        self.conn.execute(
            "INSERT OR IGNORE INTO guesses (url_key, site, guess, why) VALUES (?, ?, ?, ?)",
            (url_key(url), site_of(url), guess, why),
        )

    def record_decision(self, url: str, final: str):
        """Called when apply routes a tab: compare Z's choice to the guess."""
        key = url_key(url)
        row = self.conn.execute("SELECT guess, why FROM guesses WHERE url_key = ?", (key,)).fetchone()
        guessed, why = row if row else ("unsorted", "no stored guess")
        self.conn.execute(
            "INSERT INTO decisions (url_key, site, guessed, why, final, at) VALUES (?, ?, ?, ?, ?, ?)",
            (key, site_of(url), guessed, why, final, datetime.now(timezone.utc).isoformat()),
        )
        self.conn.execute("DELETE FROM guesses WHERE url_key = ?", (key,))

    def prune_guesses(self, keep_keys):
        """Drop guesses for tabs no longer in the triage file (Z deleted the
        line). Without this the table would only ever grow."""
        keep = set(keep_keys)
        stale = [k for (k,) in self.conn.execute("SELECT url_key FROM guesses") if k not in keep]
        self.conn.executemany("DELETE FROM guesses WHERE url_key = ?", [(k,) for k in stale])

    def forget_site(self, site: str) -> int:
        cur = self.conn.execute("DELETE FROM decisions WHERE site = ?", (site,))
        return cur.rowcount

    def record_run(self, kind: str, total: int, unsorted: int, auto_routed: int, labeled: int):
        self.conn.execute(
            "INSERT INTO runs (at, kind, total, unsorted, auto_routed, labeled) VALUES (?, ?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(), kind, total, unsorted, auto_routed, labeled),
        )

    def counts(self):
        return dict(self.conn.execute("SELECT category, COUNT(*) FROM routed GROUP BY category").fetchall())

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.commit()
        self.conn.close()


# ---------------------------------------------------------------------------
# Routing a batch (shared by `apply` and the scheduled `auto` run)
# ---------------------------------------------------------------------------

def route_batch(groups, categories, tcfg, throttle_ms: int, ledger, now, learn: bool):
    """Send each category's items to that category's destinations.

    groups:     {category: [Item]}; "unsorted" is ignored.
    categories: the "categories" config (validated).
    learn:      True for apply (Z made these choices, record decisions);
                False for auto (the tool made them, nothing to learn).

    Order inside a category: GoodLinks first, one item at a time, so a
    failure drops only that item; then the file-based destinations, each
    all-or-nothing for the items still in play. An item counts as routed
    only if every destination of its category succeeded.

    Never raises for a destination failure. Returns
    {"routed": {cat: n}, "routed_items": [Item], "failed": [(Item, why)],
     "written": [path]}.
    """
    date, stamp = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d-%H%M")
    vault = tcfg["vault_path"]
    res = {"routed": {c: 0 for c in categories}, "routed_items": [], "failed": [], "written": []}
    gl_ok = None  # checked lazily, once
    gmap = GroupMap(tcfg.get("group_map", {}), tcfg.get("group_tag_format", "tg/{group}"))

    for cat, items in groups.items():
        if cat not in categories or not items:
            continue
        sends = categories[cat].get("send", [])
        live = list(items)
        artifacts = {id(it): [] for it in live}
        for it in live:
            # "looks-like:" only explains a check line; it is not a real tag.
            it.tags = [t for t in it.tags if not t.startswith(LOOKS_LIKE)]

        for index, d in ((i, d) for i, d in enumerate(sends) if d["type"] == "goodlinks"):
            if gl_ok is None:
                gl_ok = core.goodlinks_available()
            if not gl_ok:
                res["failed"].extend((it, "GoodLinks.app not found") for it in live)
                live = []
                break
            kept = []
            for it in live:
                r = core.save_goodlinks(core.clean_url(it.url), it.tags if d.get("tags", True) else [], throttle_ms)
                if r is True:
                    kept.append(it)
                    artifacts[id(it)].append({"index": index, "spec": d, "request_accepted": True})
                else:
                    res["failed"].append((it, f"GoodLinks: {r}"))
            live = kept

        for index, d in ((i, d) for i, d in enumerate(sends) if d["type"] == "group_list"):
            if not live:
                break
            live = _write_group_notes(d, live, gmap, vault, date, res)
            verifier = FileVerifier()
            kept = []
            for it in live:
                path = dest.resolve_path(gmap.note_for(it.tags)[1], vault)
                evidence = verifier.check(d["type"], path, it.url)
                if evidence["verified"]:
                    artifacts[id(it)].append({"index": index, "spec": d, "path": os.path.abspath(path)})
                    kept.append(it)
                else:
                    res["failed"].append((it, evidence["reason"]))
            live = kept

        for index, d in ((i, d) for i, d in enumerate(sends) if d["type"] not in ("goodlinks", "group_list")):
            if not live:
                break
            try:
                if d["type"] == "list":
                    path = dest.write_list(d, live, vault, date)
                elif d["type"] == "media_list":
                    path = dest.write_media_list(d, live, vault)
                else:  # safari_bookmarks
                    path = dest.write_safari_bookmarks(d, live, stamp)
                if path not in res["written"]:
                    res["written"].append(path)
                verifier = FileVerifier()
                kept = []
                for it in live:
                    evidence = verifier.check(d["type"], path, it.url)
                    if evidence["verified"]:
                        artifacts[id(it)].append({"index": index, "spec": d, "path": os.path.abspath(path)})
                        kept.append(it)
                    else:
                        res["failed"].append((it, evidence["reason"]))
                live = kept
            except OSError as e:
                res["failed"].extend((it, f"{dest.describe(d)}: {e}") for it in live)
                live = []

        for it in live:
            ledger.record(it.url, it.title, cat)
            ledger.record_artifacts(it.url, cat, artifacts[id(it)])
            if learn:
                ledger.record_decision(it.url, cat)
        res["routed"][cat] += len(live)
        res["routed_items"].extend(live)
        ledger.commit()  # per category: a crash later keeps this work
    return res


def _write_group_notes(d, items, gmap, vault, date, res):
    """group_list: one dated block per group note. Returns the items that
    were written; the rest are added to res["failed"] and stay in the file."""
    by_note, kept = {}, []
    for it in items:
        hit = gmap.note_for(it.tags)
        if not hit:
            res["failed"].append((it, "group-notes: this tab's Tab Group has no note in group_map"))
            continue
        by_note.setdefault(hit, []).append(it)
    for (name, note), its in by_note.items():
        stem = os.path.splitext(os.path.basename(note))[0]
        spec = {"type": "list", "file": note, "tags": d.get("tags", False), "comments": d.get("comments", True),
                "header": f"# {stem}\n\nLinks saved from the Safari Tab Group \"{name}\" by tab-triage.\n"}
        try:
            path = dest.write_list(spec, its, vault, date)
            if path not in res["written"]:
                res["written"].append(path)
            kept.extend(its)
        except OSError as e:
            res["failed"].extend((it, f"{note}: {e}") for it in its)
    return kept


def closes_tabs(category: str, categories) -> bool:
    """Per-category "close_tab". Defaults to true, except for skip: skipped
    tabs are things like webmail and calendars, which you are probably
    still using."""
    return bool(categories.get(category, {}).get("close_tab", category != "skip"))


def tabs_to_close(routed_items, categories, tcfg):
    """Exact URLs eligible for a separate interactive closure review."""
    if not tcfg.get("close_tabs", False):
        return []
    keep = [d.lower() for d in tcfg.get("close_tabs_keep_domains", [])]
    out = []
    for it in routed_items:
        if not closes_tabs(it.category, categories):
            continue
        host = core.host_of(it.url)
        if any(k in host for k in keep):
            continue
        out.append(it.url)
    return out
