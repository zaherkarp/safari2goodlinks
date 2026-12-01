"""Read-only archive evidence and occurrence-preserving cleanup inventories."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

import core
import destinations
from groups import GroupMap


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class _Bookmarks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = set()

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self.urls.update(v for k, v in attrs if k.lower() == "href" and v)


class FileVerifier:
    """Cache file reads within one review, never across separate approvals."""

    def __init__(self):
        self.files = {}

    def check(self, kind, path, url):
        path = os.path.abspath(os.path.expanduser(path))
        evidence = {"type": kind, "path": path, "saved_url": core.clean_url(url),
                    "verified": False, "checked_at": timestamp()}
        try:
            cache_key = (kind, path)
            if cache_key not in self.files:
                data = Path(path).read_bytes()
                text = data.decode("utf-8")
                if kind == "safari_bookmarks":
                    parser = _Bookmarks()
                    parser.feed(text)
                    links = parser.urls
                else:
                    links = set(destinations._LINK_URL_RE.findall(text))
                self.files[cache_key] = (links, hashlib.sha256(data).hexdigest())
            links, digest = self.files[cache_key]
            wanted = (evidence["saved_url"] if kind == "safari_bookmarks"
                      else core.md_escape_url(evidence["saved_url"]))
            found = wanted in links
            evidence.update(verified=found, sha256=digest,
                            reason="Saved link found in file" if found else "Exact saved link is missing")
        except (OSError, UnicodeError, ValueError) as e:
            evidence["reason"] = f"Cannot verify file: {e}"
        return evidence


def pending(kind, url, reason):
    return {"type": kind, "saved_url": core.clean_url(url), "verified": False,
            "checked_at": timestamp(), "reason": reason}


class ArchiveVerifier:
    """Legacy rows are routing history; verify actual destinations on every run."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.files = FileVerifier()
        self.conn = None
        self.has_archives = False
        path = Path(cfg["ledger"]).expanduser()
        if path.exists():
            self.conn = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)
            self.has_archives = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archives'").fetchone() is not None

    def close(self):
        if self.conn:
            self.conn.close()

    def lookup(self, url):
        if self.conn is None:
            return None, []
        if self.has_archives:
            row = self.conn.execute(
                "SELECT category, artifacts FROM archives WHERE url = ?", (url,)).fetchone()
            if row:
                return row[0], json.loads(row[1])
        # Deliberately do not use url_key: a fragment variant is a different
        # cleanup target even though collection historically deduplicated it.
        row = self.conn.execute("SELECT category FROM routed WHERE url = ?", (url,)).fetchone()
        return (row[0], []) if row else (None, [])

    def check(self, url, tags=()):
        category, artifacts = self.lookup(url)
        sends = self.cfg["categories"].get(category, {}).get("send", [])
        if category == "skip" or not sends:
            return category, [pending("none", url, "No archived destination for this exact URL")]
        evidence = []
        for i, spec in enumerate(sends):
            kind = spec["type"]
            artifact = next((a for a in artifacts if a.get("index") == i and a.get("spec") == spec), None)
            if kind == "goodlinks":
                evidence.append(pending(kind, url, "GoodLinks request acceptance does not confirm storage"))
                continue
            path = artifact.get("path") if artifact else None
            if not path and kind in ("list", "media_list"):
                path = destinations.resolve_path(spec["file"], self.cfg["vault_path"])
            elif not path and kind == "group_list":
                note = GroupMap(self.cfg.get("group_map", {}), self.cfg.get("group_tag_format", "tg/{group}")).note_for(tags)
                if note:
                    path = destinations.resolve_path(note[1], self.cfg["vault_path"])
            if path:
                evidence.append(self.files.check(kind, path, url))
            else:
                evidence.append(pending(kind, url, "No saved artifact path recorded"))
        return category, evidence


def build_manifest(records, cfg, snapshot, held_keys=()):
    """IDs identify rows in this manifest, not live tabs or group objects."""
    verifier = ArchiveVerifier(cfg)
    manifest_id = str(uuid.uuid4())
    items = []
    rules = core.TagRules(cfg)
    try:
        for index, record in enumerate(records, 1):
            url = record["url"]
            category, evidence = verifier.check(url, [record["source"]])
            verified = bool(evidence) and all(e["verified"] for e in evidence)
            held = core.url_key(url) in held_keys
            excluded = rules.should_skip(url) or category == "skip"
            policy = cfg["categories"].get(category, {}).get("close_tab", category != "skip")
            kept_domain = any(d.lower() in core.host_of(url) for d in cfg.get("close_tabs_keep_domains", []))
            items.append({"occurrence_id": f"{manifest_id}:{index}", "ordinal": index,
                          "source": record["source"], "title": record["title"], "url": url,
                          "category": category, "archive_verified": verified,
                          "status": "held" if held else "skipped" if excluded else "verified" if verified else "pending",
                          "eligible_for_review": verified and not held and not excluded and bool(policy) and not kept_domain,
                          "destinations": evidence, "live_target": None, "closure_approved": False})
    finally:
        verifier.close()
    return {"schema_version": 1, "manifest_id": manifest_id, "generated_at": timestamp(),
            "inventory_kind": "snapshot", "snapshot": snapshot,
            "requires_live_reconciliation": True, "closure_authorized": False,
            "items": items}
