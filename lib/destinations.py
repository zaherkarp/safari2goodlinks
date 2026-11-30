"""Where each category's tabs go.

A category in rules.json lists one or more destinations under "send":

    "categories": {
      "read":  {"send": [{"type": "goodlinks"}]},
      "movie": {"send": [{"type": "media_list", "file": "media/Tab media inbox.md",
                          "section": "MOVIES"}]},
      "skip":  {"send": [], "close_tab": false}
    }

Destination types:

  goodlinks         Save to GoodLinks through its URL scheme.
                    Options: "tags" (default true): send the line's tags.
  list              Append a dated block of links to a markdown note.
                    Options: "file" (required), "header" (first lines when
                    the note is created), "group_by_tag" (default false:
                    group under ### headings by first topic tag), "tags"
                    (default true: keep tags on each line), "comments"
                    (default true: keep text typed after the tags).
  media_list        Add links under a "## SECTION" (and optional
                    "### Subsection") of a markdown file, in exactly the
                    format deterministic-media-metadata-generator reads.
                    Options: "file", "section" (both required),
                    "subsection", "header".
  safari_bookmarks  Write a Netscape bookmarks HTML file to import into
                    Safari. Options: "dir" (default ~/Downloads).
  group_list        Like "list", but each tab goes to the note its Tab Group
                    maps to in "group_map" (see groups.py). Used by the
                    "group-notes" category. Options: "tags" (default false),
                    "comments" (default true).

An empty "send" list (like "skip") records the tab in the ledger and does
nothing else. Relative "file" paths are inside vault_path; "~/..." and
absolute paths are used as-is. A missing folder inside an existing vault
is created; a missing vault is an error (vault_path is probably wrong).

Writers only add lines. They never rewrite or reorder what is already in
a note, so hand edits are safe.
"""

from __future__ import annotations

import html
import os
import re
from datetime import datetime, timezone

import core

TYPES = ("goodlinks", "list", "media_list", "safari_bookmarks", "group_list")

# Tags that say where a tab came from rather than what it is about. They are
# kept on GoodLinks saves but ignored when picking a topic heading.
SOURCE_TAG_PREFIXES = ("tg/", "device/", "page:", "read:", "looks-like:")
SOURCE_TAGS = {"window"}


class ConfigError(Exception):
    """Bad "categories" config. The message is shown to the user."""


def topic_tags(tags):
    return [t for t in tags if t not in SOURCE_TAGS and not t.startswith(SOURCE_TAG_PREFIXES)]


# ---------------------------------------------------------------------------
# Config validation and description
# ---------------------------------------------------------------------------

CATEGORY_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
RESERVED = {"unsorted", "check"}


def validate_categories(categories: dict):
    """Raise ConfigError on anything that would fail at apply time.

    Checking up front means a typo in rules.json stops `collect` with a
    clear message, instead of surfacing days later as a failed apply.
    """
    if not isinstance(categories, dict) or not categories:
        raise ConfigError('"categories" must be a non-empty object')
    for name, cat in categories.items():
        where = f'categories["{name}"]'
        if not CATEGORY_NAME_RE.match(name):
            raise ConfigError(f"{where}: names must be lowercase letters, digits and dashes")
        if name in RESERVED:
            raise ConfigError(f'{where}: "{name}" is a reserved section name')
        if not isinstance(cat, dict) or not isinstance(cat.get("send", []), list):
            raise ConfigError(f'{where}: expected {{"send": [ ... ]}}')
        for i, d in enumerate(cat.get("send", [])):
            dw = f"{where}.send[{i}]"
            t = d.get("type") if isinstance(d, dict) else None
            if t not in TYPES:
                raise ConfigError(f"{dw}: type must be one of {', '.join(TYPES)}; got {t!r}")
            if t in ("list", "media_list") and not d.get("file"):
                raise ConfigError(f'{dw}: {t} needs a "file"')
            if t == "media_list" and not d.get("section"):
                raise ConfigError(f'{dw}: media_list needs a "section" (e.g. "MOVIES")')


def describe(dest: dict) -> str:
    """Short human description, used in the triage file's help comment."""
    t = dest["type"]
    if t == "goodlinks":
        return "GoodLinks"
    if t == "safari_bookmarks":
        return "Safari import file"
    if t == "list":
        return dest["file"]
    if t == "group_list":
        return "the note for its Tab Group (group_map)"
    where = dest["section"] + (f" / {dest['subsection']}" if dest.get("subsection") else "")
    return f"{dest['file']} ({where})"


def describe_category(cat: dict) -> str:
    sends = cat.get("send", [])
    return " + ".join(describe(d) for d in sends) if sends else "nowhere (never shown again)"


def resolve_path(path: str, vault: str) -> str:
    path = os.path.expanduser(path)
    return path if os.path.isabs(path) else os.path.join(os.path.expanduser(vault), path)


def needs_vault(dest: dict) -> bool:
    """True if the destination writes inside vault_path."""
    if dest["type"] == "group_list":
        return True
    return dest["type"] in ("list", "media_list") and not os.path.isabs(os.path.expanduser(dest["file"]))


# ---------------------------------------------------------------------------
# list: dated block appended to a note
# ---------------------------------------------------------------------------

def _require_parent(path: str, vault: str):
    """Make sure the note's folder exists.

    A missing folder INSIDE an existing vault is created (e.g. a new tabs/
    folder for group notes). Anything else missing is an error: if the
    vault itself is missing, vault_path is wrong, and writing a stray tree
    somewhere is worse than failing.
    """
    parent = os.path.dirname(path)
    if not parent or os.path.isdir(parent):
        return
    vault = os.path.realpath(os.path.expanduser(vault))
    inside = os.path.realpath(parent).startswith(vault + os.sep)
    if inside and os.path.isdir(vault):
        os.makedirs(parent, exist_ok=True)
        return
    raise FileNotFoundError(f"folder does not exist: {parent} (check vault_path and the destination's file)")


def _default_header(path: str) -> str:
    return f"# {os.path.splitext(os.path.basename(path))[0]}\n"


def write_list(dest: dict, items, vault: str, date: str) -> str:
    """Append "## <date>" and one line per item. Returns the file path."""
    path = resolve_path(dest["file"], vault)
    _require_parent(path, vault)
    keep_tags = dest.get("tags", True)
    keep_comments = dest.get("comments", True)

    def line(it):
        bare = type(it)(title=it.title, url=core.clean_url(it.url), category=it.category,
                        tags=it.tags if keep_tags else [],
                        comment=it.comment if keep_comments else "")
        return bare.to_line()

    parts = [f"\n## {date}\n"]
    if dest.get("group_by_tag"):
        groups = {}
        for it in items:
            topics = topic_tags(it.tags)
            groups.setdefault(topics[0] if topics else "other", []).append(it)
        for topic, its in groups.items():
            parts.append(f"\n### {topic}\n")
            parts.extend(line(it) + "\n" for it in its)
    else:
        parts.append("\n")
        parts.extend(line(it) + "\n" for it in items)

    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8") as f:
        if new:
            f.write(dest.get("header") or _default_header(path))
        f.write("".join(parts))
    return path


# ---------------------------------------------------------------------------
# media_list: lines under ## SECTION / ### Subsection
# ---------------------------------------------------------------------------

# Invisible formatting characters some sites put in <title> (Letterboxd
# starts titles with U+200E LEFT-TO-RIGHT MARK).
_INVISIBLE_RE = re.compile("[​-‏‪-‮⁠-⁤﻿]")
_TITLE_SEPARATORS = (" | ", " - ", " – ", " — ", " • ", " · ")
# After a site name is stripped, a remaining tail that only names the kind
# of work ("Berserk | Manga - MyAnimeList.net") is dropped too.
_KIND_WORDS = {"manga", "anime", "manhwa", "manhua", "light novel", "novel", "comic",
               "movie", "film", "tv series", "tv show", "series", "game", "book"}
# IMDb-style type tags: "(TV Series 2023- )", "(TV Mini Series 2019)",
# "(Video Game 2017)". Reduced to "(2023)", which the media generator reads
# as a year hint; left alone, it mangles the dash and loses the year.
_TYPE_TAG_RE = re.compile(
    r"\s*\((?:TV (?:Mini[ -])?Series|TV Episode|TV Movie|TV Special|Video Game|Video|Podcast Series)"
    r"\s*(\d{4})?[^)]*\)", re.I)
# Store phrasing around a title: "Save 50% on Hollow Knight on Steam".
_SAVE_PREFIX_RE = re.compile(r"^Save \d+% on\s+", re.I)
# Manga reader pages put the chapter, not the series, in the title:
# "(#015) Monkey Hunting | MANGA Plus", "11 | Chapter 220: Berserk",
# "Berserk - Chapter 220". Reduced to the series, which is what a lookup
# can match. Leading "(#015)" / "11 | Chapter 220:" go; so do trailing
# "- Chapter 220" tails and reader-site names the domain label misses.
_CHAPTER_PREFIX_RE = re.compile(r"^\s*(?:\(#?\d+\)\s*|\d+\s*\|\s*(?:Chapter|Ch\.?|Episode)\s*[\d.]+\s*[:\-]\s*)", re.I)
_CHAPTER_SUFFIX_RE = re.compile(r"\s*[:|\-\u2013]\s*(?:Chapter|Ch\.?)\s*[\d.]+\b.*$", re.I)
_READER_TAILS = ("manga plus", "manga reader", "manga online", "read manga")
# Store home pages: "Split Fiction Home: Electronic Arts" -> "Split Fiction".
_HOME_SUFFIX_RE = re.compile(r"\s+Home(?:\s*:.*)?$")
# Site names that differ from the domain's own label.
_SITE_ALIASES = {"steampowered": ("steam",), "themoviedb": ("tmdb", "the movie database")}


def clean_media_title(title: str, url: str) -> str:
    """Make a tab title usable as a media list entry.

    - strips invisible characters;
    - drops trailing " - IMDb" / " | Letterboxd" style segments that name
      the site, so the metadata lookup searches for the work, not the site;
    - replaces [ ] with ( ), because the media generator's link pattern
      does not allow "]" inside link text.
    - reduces manga chapter pages to the series and drops "Home: Publisher"
      store tails;
    - turns IMDb's "(TV Series 2023- )" into "(2023)" and drops store
      phrasing like "Save 50% on ... on Steam".
    Years stay: the generator uses them as hints.
    """
    t = _INVISIBLE_RE.sub("", title or "").strip()
    t = _CHAPTER_PREFIX_RE.sub("", t)
    host = core.site_of(url)
    parts = host.split(".")
    label = parts[-2] if len(parts) >= 2 else host
    names = (label,) + _SITE_ALIASES.get(label, ())
    stripped_site = False
    while True:
        # Always look at the RIGHTMOST separator, so "Foo | Bar - IMDb" loses
        # only " - IMDb" and keeps the real title "Foo | Bar".
        cut = max(((t.rfind(sep), sep) for sep in _TITLE_SEPARATORS), default=(-1, ""))
        pos, sep = cut
        if pos <= 0:
            break
        head, tail = t[:pos].strip(), t[pos + len(sep):].strip().lower()
        if any(n in tail for n in names):
            t, stripped_site = head, True
        elif stripped_site and tail in _KIND_WORDS:
            t = head
        elif tail in _READER_TAILS:
            t = head
        else:
            break
    # " on Steam" style suffix naming the site.
    for n in names:
        if t.lower().endswith(" on " + n) and len(t) > len(n) + 4:
            t = t[: -(len(n) + 4)].strip()
            break
    t = _SAVE_PREFIX_RE.sub("", t)
    t = _CHAPTER_SUFFIX_RE.sub("", t) or t
    t = _HOME_SUFFIX_RE.sub("", t) or t
    t = _TYPE_TAG_RE.sub(lambda m: f" ({m.group(1)})" if m.group(1) else "", t)
    t = core.one_line(t).replace("[", "(").replace("]", ")")
    return re.sub(r"\s+", " ", t).strip() or url


_LINK_URL_RE = re.compile(r"\]\(([^)\s]+)\)")


def _heading(line: str):
    """(level, text) for a markdown heading line, else None."""
    m = re.match(r"^(#{1,6})\s+(.*?)\s*$", line)
    return (len(m.group(1)), m.group(2)) if m else None


def insert_media_lines(text: str, section: str, subsection, new_lines):
    """Pure function: return `text` with `new_lines` placed correctly.

    Placement rules follow how enrich_media.py reads the file:
      - items belong under "## SECTION" (matched case-insensitively);
      - an item after a "### X" line gets topic X, so items for the
        section itself go BEFORE its first ### heading;
      - items for a subsection go at the end of that ### block.
    Missing section or subsection headings are created.
    """
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # treat a trailing newline as a line terminator

    def find(pred, start, end):
        for i in range(start, end):
            if pred(i):
                return i
        return None

    sec = find(lambda i: (_heading(lines[i]) or (0, ""))[0] in (1, 2)
               and _heading(lines[i])[1].lower() == section.lower(), 0, len(lines))
    if sec is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"## {section}")
        sec = len(lines) - 1
    # Section ends at the next heading of level 1 or 2.
    sec_end = find(lambda i: (_heading(lines[i]) or (9,))[0] <= 2, sec + 1, len(lines))
    sec_end = len(lines) if sec_end is None else sec_end

    if subsection:
        sub = find(lambda i: (_heading(lines[i]) or (0, ""))[0] >= 3
                   and _heading(lines[i])[1].lower() == subsection.lower(), sec + 1, sec_end)
        if sub is None:
            block = [f"### {subsection}"] + list(new_lines)
            insert_at = sec_end
            # Keep one blank line before the following section heading.
            while insert_at > sec + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            lines[insert_at:insert_at] = [""] + block if lines[insert_at - 1].strip() else block
        else:
            sub_end = find(lambda i: _heading(lines[i]) is not None, sub + 1, sec_end)
            insert_at = sec_end if sub_end is None else sub_end
            while insert_at > sub + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            lines[insert_at:insert_at] = list(new_lines)
    else:
        first_sub = find(lambda i: (_heading(lines[i]) or (0,))[0] >= 3, sec + 1, sec_end)
        insert_at = sec_end if first_sub is None else first_sub
        while insert_at > sec + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines[insert_at:insert_at] = list(new_lines)

    # Blank line before every ## heading that follows content, for readability.
    out = []
    for ln in lines:
        h = _heading(ln)
        if h and h[0] <= 2 and out and out[-1].strip():
            out.append("")
        out.append(ln)
    return "\n".join(out) + "\n"


def write_media_list(dest: dict, items, vault: str) -> str:
    """Add items to a media inbox file. Skips URLs already in the file."""
    path = resolve_path(dest["file"], vault)
    _require_parent(path, vault)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
    else:
        text = dest.get("header") or (
            _default_header(path)
            + "\nFilled by tab-triage. Feed this file to enrich_media.py, then clear the lines it made notes for.\n"
        )
    present = {core.url_key(u) for u in _LINK_URL_RE.findall(text)}
    new_lines = []
    for it in items:
        key = core.url_key(core.clean_url(it.url))
        if key in present:
            continue
        present.add(key)
        new_lines.append(f"- [{clean_media_title(it.title, it.url)}]({core.md_escape_url(core.clean_url(it.url))})")
    if new_lines:
        text = insert_media_lines(text, dest["section"], dest.get("subsection"), new_lines)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------------------
# safari_bookmarks: Netscape HTML import file
# ---------------------------------------------------------------------------

def bookmarks_html(items, folder: str) -> str:
    """Netscape bookmark file, the format Safari's File > Import From >
    Bookmarks HTML File reads. All links go into one folder named `folder`,
    which Safari places inside its "Imported" folder.
    """
    now = int(datetime.now(timezone.utc).timestamp())
    rows = [
        f'        <DT><A HREF="{html.escape(core.clean_url(it.url), quote=True)}" ADD_DATE="{now}">'
        f"{html.escape(it.title or it.url)}</A>"
        for it in items
    ]
    return (
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>\n"
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">\n'
        "<TITLE>Bookmarks</TITLE>\n"
        "<H1>Bookmarks</H1>\n"
        "<DL><p>\n"
        f"    <DT><H3 ADD_DATE=\"{now}\">{html.escape(folder)}</H3>\n"
        "    <DL><p>\n"
        + "\n".join(rows)
        + "\n    </DL><p>\n"
        "</DL><p>\n"
    )


def write_safari_bookmarks(dest: dict, items, stamp: str) -> str:
    """Write the import file and return its path. Never overwrites: the
    filename carries date and time, with a counter if that still collides."""
    out_dir = os.path.expanduser(dest.get("dir", "~/Downloads"))
    if not os.path.isdir(out_dir):
        raise FileNotFoundError(f"folder does not exist: {out_dir} (check the safari_bookmarks dir)")
    base = os.path.join(out_dir, f"tab-triage-bookmarks-{stamp}")
    path, n = base + ".html", 1
    while os.path.exists(path):
        n += 1
        path = f"{base}-{n}.html"
    with open(path, "x", encoding="utf-8") as f:
        f.write(bookmarks_html(items, f"From tabs {stamp}"))
    return path
