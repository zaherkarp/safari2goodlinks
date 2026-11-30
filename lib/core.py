"""Small shared helpers for tab-triage: URLs, tags, markdown, GoodLinks.

Everything here is pure Python standard library so it runs on the
python3 that ships with macOS (3.9 via the Command Line Tools) and on
Linux for the unit tests. Nothing in this module talks to Safari; the
only side effect is `save_goodlinks`, which shells out to `open`.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
import urllib.parse


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def norm_tag(t: str) -> str:
    """Lowercase a tag and turn spaces into dashes ("Deep Work" -> "deep-work")."""
    return t.strip().lower().replace(" ", "-")


def host_of(url: str) -> str:
    """Return the lowercased hostname of a URL, or "" if it cannot be parsed."""
    try:
        return urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return ""


def url_key(url: str) -> str:
    """Identity of a URL for dedupe and the triage ledger.

    - The #fragment is dropped: page.html#intro and page.html#usage are
      the same page.
    - Parentheses are percent-encoded the same way md_escape_url does it,
      so a URL read back from the triage file matches the URL collected
      from Safari.
    Scheme, host, path and query are kept as-is; anything more aggressive
    (trailing slashes, utm_ params) risks merging different pages.
    """
    base = url.split("#", 1)[0]
    return base.replace("(", "%28").replace(")", "%29")


# Query parameters that only say who sent you or where you clicked from.
# Removed when a link is written to GoodLinks, a note or an import file, so
# nothing like a newsletter subscriber token ends up in your notes. Matched
# by name, case-insensitively. Anything not listed is kept, because other
# parameters can change the page.
TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "yclid", "twclid", "igshid",
    "mc_cid", "mc_eid", "mkt_tok", "hashed_user", "_hsenc", "_hsmi",
    "cndid", "share_id", "ref_src", "s_cid",
}
TRACKING_PREFIXES = ("utm_",)


def clean_url(url: str) -> str:
    """The URL without tracking parameters. Everything else is untouched:
    the remaining parameters keep their order and exact spelling, and so
    does the #fragment. Used only for OUTPUT. The ledger and the tab closer
    keep the original URL, because that is what Safari shows."""
    base, hash_, frag = url.partition("#")
    path, q, query = base.partition("?")
    if not q:
        return url
    keep = []
    for part in query.split("&"):
        name = part.split("=", 1)[0].lower()
        if name in TRACKING_PARAMS or name.startswith(TRACKING_PREFIXES):
            continue
        keep.append(part)
    out = path + ("?" + "&".join(keep) if keep else "")
    return out + hash_ + frag


def site_of(url: str) -> str:
    """Hostname without port and without a leading "www.".

    This is the unit the triage tool learns from: moving three tabs from
    www.seriouseats.com to "note" teaches a rule for seriouseats.com.
    Subdomains stay distinct (foo.substack.com is not bar.substack.com),
    because one platform domain often hosts very different sites.
    """
    host = host_of(url).rsplit("@", 1)[-1]   # drop any user:pass@
    host = host.split(":", 1)[0]               # drop :port
    return host[4:] if host.startswith("www.") else host


def dedupe_keep_order(items):
    """Drop empty and repeated values while keeping first-seen order."""
    out = []
    seen = set()
    for t in items:
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


# ---------------------------------------------------------------------------
# Markdown escaping (triage file and vault lists)
# ---------------------------------------------------------------------------

# Every character Python's str.splitlines() treats as a line break. A page
# title containing one (U+2028 is the usual suspect) would split its line
# in any tool that reads the file that way, so titles get spaces instead.
_LINE_BREAKS_RE = re.compile("[\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")


def one_line(s: str) -> str:
    """Replace every kind of line break with a space."""
    return _LINE_BREAKS_RE.sub(" ", s)


def md_escape_link_text(s: str) -> str:
    """Escape characters that break markdown link text: \\ [ ] and line breaks."""
    return one_line(s.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]"))


def md_escape_url(s: str) -> str:
    """Escape characters that break markdown link URLs: ( ) and newlines.

    Percent-encoding parentheses keeps the URL valid (servers decode
    %28/%29 back to parentheses) while letting the markdown parser find
    the closing ")" of the link.
    """
    return s.replace("(", "%28").replace(")", "%29").replace("\n", "")


# ---------------------------------------------------------------------------
# Skip + tag rules (config/rules.json)
# ---------------------------------------------------------------------------

class TagRules:
    """Compiled skip_url_* and *_tags sections of rules.json.

    Compiling once up front means a bad regex is reported a single time
    (as a warning) instead of on every tab.
    """

    def __init__(self, cfg: dict, warn=None):
        # `warn` lets tests capture warnings; default prints to stderr.
        self._warn = warn or (lambda msg: print(msg, file=sys.stderr))

        self.skip_prefixes = tuple(cfg.get("skip_url_prefixes", []))

        # Validate and compile skip regexes (reject invalid patterns early)
        self.skip_regex = []
        for p in cfg.get("skip_url_regex", []):
            try:
                self.skip_regex.append(re.compile(p))
            except re.error as e:
                self._warn(f"Warning: invalid skip_url_regex pattern {p!r}: {e}")

        self.domain_tags = cfg.get("domain_tags", {})

        # Pre-compile and validate keyword_tags regexes
        self.keyword_tags = []
        for rule in cfg.get("keyword_tags", []):
            if "tags" not in rule:
                self._warn(f"Warning: keyword_tags rule missing 'tags' key, skipping: {rule!r}")
                continue
            try:
                pat = re.compile(rule["pattern"], re.I)
                self.keyword_tags.append((pat, rule))
            except (re.error, KeyError) as e:
                self._warn(f"Warning: invalid keyword_tags rule {rule.get('pattern', '?')!r}: {e}")

    # -- skipping ----------------------------------------------------------

    def should_skip(self, url: str):
        """Check if a URL should be dropped before triage.

        Returns False if the URL is fine, or a string describing why it is
        skipped (only counted in the collect report).
        """
        if not url:
            return "empty URL"
        for p in self.skip_prefixes:
            if url.startswith(p):
                return f"unsaveable URL (prefix: {p})"
        for rx in self.skip_regex:
            if rx.search(url):
                return f"blocked pattern ({rx.pattern})"
        return False

    # -- tagging -----------------------------------------------------------

    def content_tags(self, url: str, title: str):
        """Topic tags from the URL and title (domain_tags + keyword_tags).

        Source tags (window / tg/<group> / device/<name>) are added by the
        collectors, not here.
        """
        tags = []
        host = host_of(url)
        for k, v in self.domain_tags.items():
            if k.lower() in host:
                tags.extend([norm_tag(x) for x in v])

        title_l = (title or "").lower()
        url_l = url.lower()
        for pat, rule in self.keyword_tags:
            fields = rule.get("fields", ["title", "url"])
            hay = ""
            if "title" in fields:
                hay += title_l + " "
            if "url" in fields:
                hay += url_l
            if pat.search(hay):
                tags.extend([norm_tag(x) for x in rule["tags"]])
        return dedupe_keep_order(tags)

# ---------------------------------------------------------------------------
# GoodLinks output
# ---------------------------------------------------------------------------

def goodlinks_available() -> bool:
    """True if GoodLinks.app is installed (asks Launch Services via `open -Ra`)."""
    try:
        return subprocess.run(["open", "-Ra", "GoodLinks"], capture_output=True).returncode == 0
    except FileNotFoundError:  # no `open` command: not macOS
        return False


def goodlinks_save_url(url: str, tags) -> str:
    """Build the goodlinks:// x-callback URL for one save (no side effects)."""
    return "goodlinks://x-callback-url/save?quick=1&url={u}&tags={t}".format(
        u=urllib.parse.quote(url, safe=""),
        t=urllib.parse.quote(" ".join(tags), safe=""),
    )


def save_goodlinks(url: str, tags, throttle_ms: int):
    """Save via GoodLinks URL scheme (triggers iCloud sync).

    Returns True on success, or an error string on failure. Sleeps
    `throttle_ms` after each call because GoodLinks drops requests that
    arrive too quickly.
    """
    result = subprocess.run(["open", goodlinks_save_url(url, tags)], capture_output=True)
    time.sleep(throttle_ms / 1000.0)
    if result.returncode != 0:
        stderr_msg = result.stderr.decode("utf-8", errors="replace").strip()
        return f"open exited {result.returncode}: {stderr_msg}" if stderr_msg else f"open exited {result.returncode}"
    return True
