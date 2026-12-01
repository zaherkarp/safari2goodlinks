"""Tab Group mapping: let the Safari Tab Group a tab sits in decide where
it goes, with a dead-letter section ("check") for tabs that look misfiled.

Config, "group_map" in rules.json, keyed by Tab Group name:

    "group_map": {
      "to read":  { "category": "read", "strict": true },
      "to watch": { "category": ["movie", "show", "read"], "strict": true },
      "keebs":    { "note": "keyboards/Keebs tabs.md" }
    }

  "category"  A category, or a list of allowed categories. With a list,
              the URL rules pick which one (an IMDb page in "to watch"
              goes to movie, a YouTube video to read).
  "also"      Extra categories a URL rule may choose in this group without
              the tab being held: "to read" with "also": ["manga"] sends a
              manga page to manga. It never applies to tabs no rule
              recognises, which still follow "category".
  "strict"    Hold tabs that look misfiled in the "check" section instead
              of filing them: a URL rule says something other than the
              group (a YouTube video in "to manga"), or, for a list, no
              rule could choose between the allowed categories.
  "note"      Save every tab of the group into this one note (relative to
              vault_path), through the "group-notes" category. Skip rules
              still apply: a login page in a topic group goes to check,
              not into the note.

Group names match case-insensitively with spaces and dashes treated the
same. A name may also match the start of a longer group name, so
"bags and containers" matches "bags and containers for travel".

Tabs from groups with no entry are guessed from their URL as usual.
"""

from __future__ import annotations

from dataclasses import dataclass

from classify import UNSORTED, Guess
from core import norm_tag

CHECK = "check"              # dead-letter section: held for a decision
GROUP_NOTES = "group-notes"  # category whose destination is the group's note
LOOKS_LIKE = "looks-like:"   # tag on check lines: what the URL rule said


@dataclass
class Decision:
    category: str
    why: str
    auto: bool = False
    looks_like: str = ""     # set only for CHECK: the URL rule's category


def _key(name: str) -> str:
    """Normalize a group name for matching: lowercase, dashes, no trailing dots."""
    return norm_tag(name.strip().rstrip(".").rstrip("…").strip())


class GroupMap:
    def __init__(self, group_map: dict, group_tag_format: str = "tg/{group}"):
        self.entries = {}       # normalized key -> (display name, entry)
        for name, entry in (group_map or {}).items():
            self.entries[_key(name)] = (name, entry)
        # Tag prefix for Tab Group sources, e.g. "tg/" from "tg/{group}".
        self.prefix = norm_tag(group_tag_format.split("{group}", 1)[0])
        self.matched = set()    # keys that matched at least one tab (for lint)
        self.unmapped = set()   # group names seen with no entry (for lint)

    # -- lookup --------------------------------------------------------------

    def group_of(self, tags):
        """The tab's Tab Group name (normalized), from its first source tag."""
        for t in tags:
            if self.prefix and t.startswith(self.prefix):
                return t[len(self.prefix):]
        return None

    def lookup(self, group: str):
        """(key, display name, entry) for a normalized group name, or None.
        Exact match first, then a unique prefix match."""
        if group in self.entries:
            return (group,) + self.entries[group]
        hits = [k for k in self.entries if group.startswith(k + "-")]
        if len(hits) == 1:
            return (hits[0],) + self.entries[hits[0]]
        return None

    def note_for(self, tags):
        """Vault-relative note path for a tab's group, or None."""
        g = self.group_of(tags)
        hit = self.lookup(g) if g else None
        return (hit[1], hit[2]["note"]) if hit and hit[2].get("note") else None

    def notes(self):
        """{display name: note path} for every note mapping."""
        return {name: e["note"] for name, e in self.entries.values() if e.get("note")}

    # -- deciding --------------------------------------------------------------

    def decide(self, tags, guess: Guess):
        """Combine the URL guess with the tab's group. None = no mapping."""
        group = self.group_of(tags)
        if not group:
            return None
        hit = self.lookup(group)
        if not hit:
            self.unmapped.add(group)
            return None
        key, name, entry = hit
        self.matched.add(key)
        where = f'group "{name}"'

        if entry.get("note"):
            if guess.category == "skip":
                return Decision(CHECK, f"{where} keeps a note, but this looks skippable ({guess.why})",
                                looks_like="skip")
            return Decision(GROUP_NOTES, f"{where} -> {entry['note']}")

        allowed = entry.get("category")
        allowed = [allowed] if isinstance(allowed, str) else list(allowed or [])
        strict = entry.get("strict", False)
        also = entry.get("also") or []
        if guess.category in allowed or guess.category in also:
            # Group and URL agree; an auto rule may still send it at once.
            return Decision(guess.category, f"{where}; {guess.why}", auto=guess.auto)
        if not strict:
            return Decision(allowed[0], where)
        if guess.category == UNSORTED:
            if len(allowed) == 1:
                return Decision(allowed[0], where)
            return Decision(CHECK, f"{where} allows {' / '.join(allowed)}; no rule could choose",
                            looks_like="unknown")
        return Decision(CHECK, f"{where} says {' / '.join(allowed)}, but the URL looks like "
                               f"{guess.category} ({guess.why})", looks_like=guess.category)

    # -- lint ------------------------------------------------------------------

    def unmatched_entries(self):
        """Display names of mappings that matched no tab this run."""
        return sorted(name for k, (name, _e) in self.entries.items() if k not in self.matched)


# -- groups report -------------------------------------------------------------

def group_report(records, prefix, category_of, held_keys, url_key, should_skip):
    """Which Tab Groups are fully saved, so you can delete them in Safari.

    records      Tab Group tabs as collect reads them ({"url", "title", "source"}).
    prefix       the group tag prefix, e.g. "tg/".
    category_of  url -> category it was routed to, or None.
    held_keys    url_keys still waiting in the triage file.
    Returns [{"group", "total", "saved", "held", "open", "keep": [titles...]}]
    sorted safe-to-delete first. A tab counts as saved only when it was routed
    to a category other than "skip" (skipped tabs were saved nowhere). "open"
    is every other tab: never collected, skipped by rule, or routed to skip.
    A group is safe only when every tab is saved. Duplicate URLs count once.
    """
    groups = {}
    for r in records:
        tag = next((t for t in [r["source"]] if t.startswith(prefix)), None)
        if tag is None:
            continue
        g = groups.setdefault(tag[len(prefix):], {})
        g.setdefault(url_key(r["url"]), r)
    out = []
    for name, tabs in groups.items():
        saved = held = 0
        keep = []
        for key, r in tabs.items():
            cat = None if should_skip(r["url"]) else category_of(r["url"])
            if key in held_keys:
                held += 1
                keep.append(r["title"] or r["url"])
            elif cat and cat != "skip":
                saved += 1
            else:
                keep.append(r["title"] or r["url"])
        out.append({"group": name, "total": len(tabs), "saved": saved, "held": held,
                    "open": len(tabs) - saved - held, "keep": keep})
    return sorted(out, key=lambda g: (len(g["keep"]) > 0, g["group"]))


def validate(group_map: dict, categories) -> list:
    """Problems with "group_map", as messages. Empty list = fine."""
    problems = []
    if not isinstance(group_map, dict):
        return ['"group_map" must be an object of group name -> mapping']
    for name, e in group_map.items():
        where = f'group_map["{name}"]'
        if not isinstance(e, dict) or (("note" in e) == ("category" in e)):
            problems.append(f'{where}: give exactly one of "category" or "note"')
            continue
        if "category" in e:
            cats = [e["category"]] if isinstance(e["category"], str) else e["category"]
            if not cats or not isinstance(cats, list):
                problems.append(f'{where}: "category" must be a name or a non-empty list')
                continue
            for c in cats + list(e.get("also") or []):
                if c not in categories:
                    problems.append(f'{where}: category "{c}" is not in "categories"')
        elif not isinstance(e["note"], str) or not e["note"].endswith(".md"):
            problems.append(f'{where}: "note" must be a path ending in .md')
    return problems
