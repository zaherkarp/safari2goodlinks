"""Hand the media inbox to enrich_media.py so movies, shows, books and games
become notes the vault's media dashboard can query.

tab-triage writes "- [Title](url)" lines under "## MOVIES" and so on in
the media inbox. enrich_media.py (deterministic-media-metadata-generator)
turns each line into a note in media/items with `type`, `status: backlog`,
and a `tab_url`. It skips notes that already exist, so running this twice
is safe, and the inbox lines can be cleared by hand afterwards.

This is a separate command, not part of `apply`, because enrichment looks
each title up on Wikidata: it needs the network and takes a while.
"""

from __future__ import annotations

import os
import subprocess


class EnrichError(Exception):
    """A problem the user can fix. The message is shown as-is."""


def enrich_argv(tcfg: dict, dry_run: bool = False, no_enrich: bool = False):
    """Build the command line. Pure, so it can be tested without running it."""
    ecfg = tcfg["enrich"]
    repo = os.path.expanduser(ecfg["repo"])
    vault = os.path.expanduser(tcfg["vault_path"])
    inbox = os.path.join(vault, ecfg["inbox"])
    argv = ["uv", "run", "--project", repo, "python", os.path.join(repo, "enrich_media.py"),
            "--input", inbox, "--vault", vault, "--out-items", ecfg["out_items"]]
    if dry_run:
        argv.append("--dry-run")
    if no_enrich:
        argv.append("--no-enrich")
    return argv


def run_enrich(tcfg: dict, dry_run: bool = False, no_enrich: bool = False) -> int:
    """Run enrich_media.py. Returns its exit code."""
    ecfg = tcfg["enrich"]
    repo = os.path.expanduser(ecfg["repo"])
    inbox = os.path.join(os.path.expanduser(tcfg["vault_path"]), ecfg["inbox"])
    if not os.path.exists(os.path.join(repo, "enrich_media.py")):
        raise EnrichError(f'enrich_media.py not found in {repo}. Set "enrich.repo" in the rules file.')
    if not os.path.exists(inbox):
        raise EnrichError(f"nothing to enrich: {inbox} does not exist yet (run `apply` first).")
    return subprocess.run(enrich_argv(tcfg, dry_run, no_enrich)).returncode
