"""The triage file: a markdown checklist Z edits between collect and apply.

Layout:

    # Tab triage 2026-11-20 14:05
    <!-- tab-triage state=pending -->
    <!-- Move lines between sections. ... -->

    ## unsorted
    - [Title](https://...) `device/iphone` `dev`

    ## read
    ## note
    ## movie
    ...one section per configured category...
    ## skip

Editing rules (also written into the file as a comment):
  - Move a line to another section to change where it goes.
  - Delete a line to drop it without recording it. It will come back next
    collect if the tab is still open. Put it under "skip" to stop seeing it.
  - Text after the tags is kept as a comment. Destinations of type
    "list" (like the note inbox) write it next to the link.
  - Lines under a heading that is not a configured category (for example
    after renaming a category) are kept as unsorted, never dropped.

The state marker says whether the file's edits were applied: "pending"
lines are kept as they are by the next collect, "applied" files only
carry their unsorted lines forward.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from classify import DEFAULT_CATEGORIES, UNSORTED
from core import md_escape_link_text, md_escape_url
from groups import CHECK

# Sections that are not categories. Lines in them are never sent anywhere;
# apply keeps them in the file. "check" is the dead-letter section: tabs
# whose Tab Group and URL disagree (see groups.py).
HOLDING = (UNSORTED, CHECK)

# Read-only section listing what the scheduled run already sent, so Z can
# spot a bad "auto" rule. Its lines are not items (no leading "["), and it
# is cleared on apply because by then Z has seen it.
SENT_SECTION = "sent automatically"
SENT_COMMENT = ("<!-- Already sent by the scheduled run; listed so you can check the automatic rules.\n"
                "     Moving these lines does nothing. Cleared on apply. -->")

STATE_RE = re.compile(r"<!--\s*tab-triage state=(\w+)\s*-->")

# One item line. Link text may contain escaped characters (\[ \] \\), so it
# is matched as a run of either "\<any char>" or any char except "]" and
# "\". The URL cannot contain ")" or whitespace because md_escape_url
# percent-encodes parentheses, and real URLs have no raw spaces.
ITEM_RE = re.compile(
    r"""^\s*[-*+]\s+                    # list bullet
        (?:\[[ xX]\]\s+)?               # optional task checkbox, ignored
        \[((?:\\.|[^\]\\])*)\]          # [link text]
        \(([^)\s]+)\)                   # (url)
        (.*)$                           # tags and free-text comment
    """,
    re.X,
)
TAG_RE = re.compile(r"`([^`]+)`")
UNESCAPE_RE = re.compile(r"\\(.)")

def help_comment(descriptions) -> str:
    """The editing help at the top of the file.

    descriptions: {category: "where it goes"}, from
    destinations.describe_category, so the file always says what the
    current config does.
    """
    w = max([len(n) for n in descriptions] + [len(UNSORTED), len(CHECK)])
    pad = " " * (7 + w + 4)
    rows = [f"       {name:{w}} -> {where}" for name, where in descriptions.items()]
    return "\n".join(
        ["<!-- Move lines between sections to change where they go:"]
        + rows
        + [f"       {UNSORTED:{w}} -> decide later (kept for next run)",
           f"       {CHECK:{w}} -> held: the tab's Tab Group and its URL disagree. The looks-like tag",
           f"{pad}says what the URL suggests. Move each line to the right section.",
           "     Text after the tags is kept as a comment where the destination allows it.",
           "     Then run: bin/tab-triage apply -->"]
    )


@dataclass
class Item:
    title: str
    url: str
    category: str = UNSORTED
    tags: list = field(default_factory=list)
    comment: str = ""

    def to_line(self) -> str:
        tag_str = " ".join(f"`{t}`" for t in self.tags)
        line = f"- [{md_escape_link_text(self.title or self.url)}]({md_escape_url(self.url)})"
        if tag_str:
            line += " " + tag_str
        if self.comment:
            line += " " + self.comment
        return line


def sent_line(it, why: str) -> str:
    """One line for the "sent automatically" section."""
    return f"- {it.category}: [{md_escape_link_text(it.title or it.url)}]({md_escape_url(it.url)}) ({why})"


def render(items, generated_at: str, state: str = "pending", sent=(), descriptions=None) -> str:
    """Render items into the triage file text, grouped by category.

    descriptions: {category: "where it goes"} in display order; defaults to
    the four built-in categories. Sections are unsorted first, then these.
    sent: ready-made lines (see sent_line) for the "sent automatically"
    section, which is omitted when empty.
    """
    descriptions = descriptions or {c: c for c in DEFAULT_CATEGORIES}
    sections = HOLDING + tuple(descriptions)
    by_cat = {s: [] for s in sections}
    for it in items:
        by_cat.get(it.category, by_cat[UNSORTED]).append(it)
    parts = [f"# Tab triage {generated_at}", f"<!-- tab-triage state={state} -->", help_comment(descriptions), ""]
    for s in sections:
        parts.append(f"## {s}")
        parts.extend(it.to_line() for it in by_cat[s])
        parts.append("")
    if sent:
        parts += [f"## {SENT_SECTION}", SENT_COMMENT, *sent, ""]
    return "\n".join(parts)


def parse_line(line: str, category: str):
    """Parse one item line, or return None if it is not an item."""
    m = ITEM_RE.match(line)
    if not m:
        return None
    title = UNESCAPE_RE.sub(r"\1", m.group(1))
    rest = m.group(3)
    tags = TAG_RE.findall(rest)
    comment = TAG_RE.sub("", rest).strip()
    return Item(title=title, url=m.group(2), category=category, tags=tags, comment=comment)


def parse(text: str, categories=DEFAULT_CATEGORIES):
    """Parse a triage file. Returns (state, items, warnings); see parse_full."""
    state, items, warnings, _sent = parse_full(text, categories)
    return state, items, warnings


def parse_full(text: str, categories=DEFAULT_CATEGORIES):
    """Parse a triage file.

    Returns (state, items, warnings, sent). Items before the first heading,
    or under a heading that is not a configured category, are kept as
    unsorted with a warning: losing a tab because a category was renamed
    would be worse than asking Z to place it again. `sent` holds the raw
    lines of the "sent automatically" section, kept so a later collect
    can carry them forward until apply clears them.
    """
    sections = HOLDING + tuple(categories)
    state = None
    items, warnings, sent = [], [], []
    current = None  # None = no section yet; "" = unknown section
    # Split on "\n" only (dropping a CR from CRLF files). splitlines() would
    # also split on U+2028 and similar, which can appear inside a title.
    for n, line in enumerate((ln.rstrip("\r") for ln in text.split("\n")), 1):
        if state is None:
            m = STATE_RE.search(line)
            if m:
                state = m.group(1)
                continue
        if line.startswith("## "):
            name = line[3:].strip().lower()
            if name == SENT_SECTION:
                current = SENT_SECTION
                continue
            current = name if name in sections else ""
            if current == "":
                warnings.append(f"line {n}: section {line[3:].strip()!r} is not a configured category; "
                                "its lines are kept as unsorted")
            continue
        if current == SENT_SECTION:
            if line.startswith("- "):
                sent.append(line)
            continue
        it = parse_line(line, current or UNSORTED)
        if it is None:
            continue
        if current is None:
            warnings.append(f"line {n}: line before any section, kept as unsorted: {it.url}")
        items.append(it)
    return state, items, warnings, sent
