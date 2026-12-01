"""Opt-in, per-tab review of verified archives in the front Safari window."""

from __future__ import annotations

import collections
import json
import os
import subprocess
import sqlite3
from dataclasses import dataclass

import core
import route
from review import ArchiveVerifier


class SafariError(Exception):
    pass


@dataclass
class ClosureResult:
    closed: int = 0
    incomplete: bool = False


def run_safari(repo, action, payload=None):
    args = ["osascript", "-l", "JavaScript", os.path.join(repo, "scripts", "review_tabs.js"), action]
    if payload is not None:
        args.append(json.dumps(payload))
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise SafariError(result.stderr.strip() or "Safari query failed")
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise SafariError(f"Safari result unavailable: {e}") from e


def valid_inventory(state):
    return (isinstance(state, dict) and type(state.get("window_id")) is int
            and isinstance(state.get("tabs"), list)
            and all(isinstance(t, dict) and isinstance(t.get("url"), str)
                    and isinstance(t.get("title"), str) for t in state["tabs"]))


def close_reviewed(items, cfg, repo, held_keys=(), ask=input, say=print, runner=None):
    """No unattended caller: the CLI requires a terminal for --close-tabs."""
    runner = runner or (lambda action, payload=None: run_safari(repo, action, payload))
    allowed = set(route.tabs_to_close(items, cfg["categories"], dict(cfg, close_tabs=True)))
    rules = core.TagRules(cfg)
    allowed = {u for u in allowed if core.url_key(u) not in held_keys and not rules.should_skip(u)}
    if not allowed:
        return ClosureResult()
    outcome = ClosureResult()
    try:
        state = runner("query")
        if not valid_inventory(state):
            raise SafariError("No readable front Safari window")
        say(f"Front Safari window {state['window_id']}: {len(state['tabs'])} tabs.")
        for tab in state["tabs"]:
            say(f"  {json.dumps(tab['title'])}\n  {json.dumps(tab['url'])}")
        counts = collections.Counter(t["url"] for t in state["tabs"])
        candidates = [t for t in state["tabs"] if t["url"] in allowed]
        for tab in candidates:
            if counts[tab["url"]] != 1:
                say(f"Keep duplicate URL for manual review: {json.dumps(tab['url'])}")
                continue
            if len(state["tabs"]) <= 1:
                say("Keep the last tab for manual review.")
                break
            verifier = ArchiveVerifier(cfg)
            try:
                item = next(it for it in items if it.url == tab["url"])
                _, evidence = verifier.check(tab["url"], item.tags)
            finally:
                verifier.close()
            if not evidence or not all(e["verified"] for e in evidence):
                say(f"Keep: archive not verified for {json.dumps(tab['url'])}")
                continue
            say(f"Title: {json.dumps(tab['title'])}\nURL: {json.dumps(tab['url'])}")
            for e in evidence:
                say(f"Verified saved link: {json.dumps(e['path'])}")
            answer = ask("Type close to confirm this exact tab has no unsaved work [keep/stop]: ").strip().lower()
            if answer == "stop":
                break
            if answer != "close":
                continue
            # Neither a prior approval nor a cached file read authorizes a
            # changed destination. Re-read evidence after the user decides.
            verifier = ArchiveVerifier(cfg)
            try:
                _, evidence = verifier.check(tab["url"], item.tags)
            finally:
                verifier.close()
            if not evidence or not all(e["verified"] for e in evidence):
                say("Archive evidence changed. Stopped; the tab stays open.")
                outcome.incomplete = True
                break
            index = state["tabs"].index(tab)
            ledger = route.Ledger(cfg["ledger"])
            try:
                approval = ledger.approve_closure(tab, state, evidence)
                result = runner("close", {"inventory": state, "index": index})
                expected = dict(state, tabs=state["tabs"][:index] + state["tabs"][index + 1:])
                confirmed = (isinstance(result, dict) and result.get("status") == "closed"
                             and result.get("inventory") == expected)
                ledger.finish_closure(approval, json.dumps({"status": "verified_closed" if confirmed else "unverified",
                                                          "safari_result": result}))
            finally:
                ledger.close()
            if not confirmed:
                say("Safari changed or closure is uncertain. Stopped; re-read live state before any retry.")
                outcome.incomplete = True
                break
            outcome.closed += 1
            state = expected
    except (SafariError, OSError, ValueError, sqlite3.Error) as e:
        say(f"Stopped: {e}. Re-read live state before any retry.")
        outcome.incomplete = True
    except (EOFError, KeyboardInterrupt):
        say("Stopped by user.")
    return outcome
