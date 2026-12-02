# tab-triage

Get piled-up Safari tabs out and sorted into the places they belong. Tabs come from every window on your Mac, from your Tab Groups, and from your iPhone and iPad. Each tab gets a guessed category. You correct the guesses in a markdown file, and each tab is then sent to its category's destinations. Tabs stay open; cleanup is manual in Safari.

Categories are yours to define. The starting config has:

| Category | Goes to |
|---|---|
| `read` | GoodLinks |
| `note` | `Tab inbox.md` in the Obsidian vault |
| `bookmark` | A bookmarks file to import into Safari, plus `bookmarks/Bookmarks inbox.md` |
| `movie`, `show`, `manga`, `book`, `game` | `media/Tab media inbox.md`, in the format [deterministic-media-metadata-generator](https://github.com/zaherkarp/deterministic-media-metadata-generator) reads |
| `group-notes` | One vault note per Tab Group (e.g. keebs -> `keyboards/Keebs tabs.md`) |
| `skip` | Nowhere. Remembered so it stops coming back |
| `unsorted` | Stays in the triage file until you decide |
| `check` | Held: the tab's Tab Group and its URL disagree |

It runs on macOS with the system Python 3 and needs no other dependencies. It does not use AI. Nothing goes over the network unless you turn on page labels.

## Contents

- [Setup](#setup)
- [The loop](#the-loop)
- [Verify archives before cleanup](#verify-archives-before-cleanup)
- [Categories and destinations](#categories-and-destinations)
- [Tab Groups decide](#tab-groups-decide)
- [Rules: how tabs are guessed](#rules-how-tabs-are-guessed)
- [Running on a schedule](#running-on-a-schedule)
- [Learning from your corrections](#learning-from-your-corrections)
- [Page labels](#page-labels-off-by-default)
- [Where tabs come from](#where-tabs-come-from)
- [Other settings](#other-settings)
- [Privacy](#privacy)
- [Troubleshooting](#troubleshooting)
- [Files and tests](#files-and-tests)

## Setup

```bash
git clone https://github.com/zaherkarp/tab-triage.git
cd tab-triage
./bin/tab-triage --help
```

macOS asks for permissions the first time the tool needs them:

| Permission | Needed for | Where |
|---|---|---|
| Automation (Safari) | Reading and closing tabs in open windows | Prompted on first run |
| Full Disk Access | Tab Groups and iPhone/iPad tabs (Safari's databases) | System Settings > Privacy & Security > Full Disk Access |
| Accessibility | Only the `gui` fallback for Tab Groups | System Settings > Privacy & Security > Accessibility |

Grant these to the terminal app you run the tool from. The scheduled run needs its own grants (see [Running on a schedule](#running-on-a-schedule)).

Set `vault_path` in `config/rules.json` if your Obsidian vault is not at the default iCloud location.

## The loop

```bash
./bin/tab-triage collect --dry-run   # see each guess and the rule behind it
./bin/tab-triage collect             # write ~/Documents/tab-triage/triage.md
# open triage.md, move lines between the ## sections, save
./bin/tab-triage lint                # lines that look filed in the wrong section
./bin/tab-triage apply --dry-run     # see where everything will go (and lint again)
./bin/tab-triage apply
./bin/tab-triage apply --limit 50       # or in batches: route 50 lines, keep the rest for the next apply
./bin/tab-triage enrich              # media inbox -> notes for the media dashboard (needs network;
                                     # needs the deterministic-media-metadata-generator repo, see "enrich" in the rules)
./bin/tab-triage status
./bin/tab-triage groups --tabs       # archive evidence by group; no deletion approval
./bin/tab-triage review --output /tmp/tab-review.json  # creates a new JSON manifest
```

The triage file has one `## section` per category, after two holding sections: `unsorted` and `check`. A comment at the top says where each section goes. Editing it:

- Moving a line to another section changes where it goes.
- Text after a line's tags is kept as a comment. `list` destinations, such as the note inbox, write it next to the link.
- Deleting a line drops it for this run. It comes back next time if the tab is still open; to stop seeing it, put it under `skip`.
- Lines under a heading that is not a category, for example after you rename one, are kept as `unsorted`. They are never dropped.

`apply` sends each section to its destinations and keeps tabs open. It records every URL in a ledger (`~/.tab-triage/ledger.db`), and `collect` hides ledger URLs, so a tab you keep open is only sorted once. Use `--include-seen` to show them anyway. A routing record means the destination operation completed; it does not independently prove storage in GoodLinks.

If a destination fails, those lines stay in the triage file, `apply` exits 2, and running `apply` again retries them.

Running `collect` again before `apply` adds only the new tabs and leaves your edits alone. `collect --force` starts the file fresh.

## Verify archives before cleanup

`review` reads the configured Tab Group database snapshot and checks existing
destinations without sending links or changing the ledger. Its JSON preserves
every occurrence and full original URL, including query strings and fragments.
Each row has a manifest-local occurrence ID, destination evidence, and a pending,
verified or attested state. These IDs do not address live tabs. No manifest approves a
closure. Without `--output`, JSON goes to stdout; an output path must be new.

File destinations are checked for the exact saved link after writing and again
during review. Media deduplication keeps different fragments as separate links;
rerouting the same full saved URL does not add another line. Evidence names the
file, saved URL, check time, and file hash.
Tracking parameters removed by the configured writer remain present in the
manifest's original URL. A verified bookmarks HTML file is an archive artifact;
it does not confirm import into Safari. A verified note link does not preserve
unsaved page state.

For duplicate group-note occurrences, an exact saved link in any recorded
destination file is sufficient. Review also checks the configured notes for
that URL's snapshot occurrences. Historical collection keys are used only to
reconstruct possible note destinations, including source tags merged across
fragment variants. The link comparison still preserves the full saved URL.
Review reads only these explicit paths, never scans the vault, and reports
the actual matching file. Re-recording a URL merges its artifact records so
earlier saved paths remain available. Other required destinations are still
checked separately.

Verification describes links present in a destination file right now. Clearing
media inbox lines after `enrich` makes those tabs pending again. Review does not
follow the enriched output notes or preserve permanent verification receipts.
`groups` prints this limitation.

GoodLinks URL-scheme acceptance does not confirm storage, so those requests are
pending by default. The smallest owner override is an explicit category
`archive_attestation` in the rules file, for example:

```json
"read": {
  "send": [{"type": "goodlinks"}],
  "archive_attestation": {
    "by": "owner",
    "at": "2026-12-01T12:00:00Z",
    "routed_through": "2026-11-30T23:59:59Z",
    "note": "I accept the GoodLinks requests in this batch."
  }
}
```

Only set this after the owner chooses to accept the specified requests. It
applies to GoodLinks destinations for known exact-URL routing records in that
category at or before `routed_through`. Later requests, unknown routing times
and other categories stay pending. Both timestamps need a timezone; the cutoff
cannot follow `at`. Invalid records stay pending with a reason.

This records the owner's acceptance, not confirmed GoodLinks storage. Manifest
destinations include the attestation record with `attested: true` and
`verified: false`. A row is `attested` only when every destination is verified
or attested and at least one needs attestation. `archive_attested` and
`archive_verified` are separate, mutually exclusive flags; `groups` lists their
counts separately. Missing file evidence cannot be replaced by an attestation.
Updating the cutoff is a new owner decision. No real attestation is enabled by
default.

Existing ledger rows are preserved; legacy note destinations can be verified
from their current files. A legacy bookmark route with no recorded export path
is reported as `legacy`, with `archive_legacy: true`, when its other destinations
verify. It stays unverified and ineligible for review readiness. `groups` counts
these separately from pending items. The list destination remains visible as
verified evidence, while the missing export receipt remains explicit. Dated
filenames are not guessed and Downloads is not scanned. If another required
file is also missing, the row stays pending. Nothing inherits verification
from a fragment-stripped URL match.

Ordinary `apply` and scheduled `auto` never close tabs, even with an old
`"close_tabs": true` setting. There is no closing command in this version.
`groups` reports snapshot evidence, never permission to delete a live group.
Closure code requires a separate PR after a disposable three-tab runtime test.
The acceptance contract is in
[`docs/cleanup-acceptance.md`](docs/cleanup-acceptance.md).

## Categories and destinations

Categories live under `"categories"` in `config/rules.json`. Their order is the order of the sections in the triage file. Each category lists its destinations under `"send"`:

```json
"categories": {
  "read":  { "send": [ { "type": "goodlinks" } ] },
  "manga": { "send": [ { "type": "media_list", "file": "media/Tab media inbox.md",
                         "section": "BOOKS", "subsection": "Manga" } ] },
  "skip":  { "send": [], "close_tab": false }
}
```

Destination types:

| Type | What it does | Options |
|---|---|---|
| `goodlinks` | Saves to GoodLinks | `tags` (default `true`): send the line's tags |
| `list` | Appends a dated `## YYYY-MM-DD` block of links to a note | `file` (required), `header`, `group_by_tag`, `tags`, `comments` |
| `media_list` | Adds `- [Title](url)` lines under `## SECTION` (and `### Subsection`) | `file`, `section` (both required), `subsection`, `header` |
| `safari_bookmarks` | Writes a bookmarks HTML file. Import it with Safari's File > Import From > Bookmarks HTML File | `dir` (default `~/Downloads`) |
| `group_list` | Like `list`, but each tab goes to the note its Tab Group maps to (see [Tab Groups decide](#tab-groups-decide)) | `tags` (default `false`), `comments` |

Notes on destinations:

- Relative `file` paths are inside `vault_path`. Paths starting with `~/` or `/` are used as they are.
- Writers only add lines. They never rewrite what is already in a note.
- A missing folder inside the vault is created. A missing vault is an error, because it usually means `vault_path` is wrong.
- A category with several destinations counts a tab as sent only if all of them succeed.
- `"close_tab": false` keeps a category out of review readiness. All routing commands leave tabs open. `skip` defaults to this policy.
- `skip` always exists, even if the config leaves it out.
- `unsorted` and `check` are reserved.

To add a category, add an entry here and at least one rule for it (next section). `status` lists every category and where it goes. A mistake in this section stops `collect` with a message naming the problem.

### The media inbox

`media_list` writes in exactly the format the media metadata generator (`enrich_media.py`) reads:

```markdown
## MOVIES
- [Dune: Part Two (2024)](https://www.imdb.com/title/tt15239678/)

## BOOKS
- [Blood Meridian](https://www.goodreads.com/book/show/394535)

### Manga
- [Berserk](https://myanimelist.net/manga/2/Berserk)
```

To match that format:

- Plain section items go above any `### subsection`, because the generator gives every item below a `###` that topic.
- Tab titles are cleaned so the generator's lookup searches for the work, not the website:
  - site suffixes such as " - IMDb" or " | Letterboxd" are dropped;
  - IMDb's "(TV Series 2023– )" becomes "(2023)", which the generator reads as a year hint;
  - Steam's "on Steam" is dropped;
  - `[` `]` become `(` `)`.
- URLs already in the file are not added twice.

When you are ready, run the generator on `media/Tab media inbox.md`, then delete the lines it made notes for.

## Tab Groups decide

Most tabs already sit in a Tab Group that says what they are. `group_map` in `config/rules.json` uses that:

```json
"group_map": {
  "to read":  { "category": "read", "strict": true },
  "to watch": { "category": ["movie", "show", "read"], "strict": true },
  "keebs":    { "note": "keyboards/Keebs tabs.md" }
}
```

Each entry works one of two ways:

- **`category`** names one category, or a list of allowed ones. Every tab in the group goes there. With a list, the URL rules choose which: an IMDb page in "to watch" becomes a movie, a YouTube video becomes read.
- **`note`** saves every tab in the group to that one note, through the `group-notes` category. Each run adds a dated block, so saving a group twice only adds the new links.

Matching is forgiving. Group names match case-insensitively, with spaces and dashes treated the same. A name can also match the start of a longer group name, so "bags and containers" matches "bags and containers for travel".

Tabs from groups with no entry, and tabs not in any group, are guessed from their URL as usual. Each `collect` lists unmapped groups, and mappings that matched no tab, so typos show up.

After independently verifying archives, reconciling the live group and approving the exact action, delete the group in Safari (right-click, then Delete Tab Group). The tool does not automate group deletion. Safari's installed scripting dictionary has no Tab Group object.

### The check section (dead letters)

`"strict": true` stops misfiled tabs from going through silently. A tab goes to `## check` instead of its group's category when:

- a rule says something else, such as a YouTube video in "to manga" or a shop page in "to read";
- the group allows several categories and no rule could choose between them.

`"also": ["manga"]` lists extra categories a URL rule may choose in that group without the tab being held. With it, a manga page in "to read" goes to manga instead of check. It never applies to pages no rule recognises, which still follow `category`.

Links are written to GoodLinks, notes and import files without tracking parameters (`utm_*`, `fbclid`, `mc_eid`, `hashed_user` and similar, listed in `lib/core.py`). The triage file and the ledger keep the original URL, because that is what Safari shows and what closing a tab matches.

Note groups don't need `strict`: a project note takes anything. A login or search page in a note group still goes to check, because it is probably junk.

Each check line carries a tag such as `looks-like:read`, which says what the URL suggests. Move the line to the right section. Lines you leave in check stay there on every run until you move them, and they are never sent anywhere. The tag is removed before a tab is sent anywhere.

### Lint

`tab-triage lint` checks the triage file for lines that look filed in the wrong section. `apply --dry-run` runs the same checks. A line is flagged when:

- a rule disagrees with its section;
- its strict group disagrees with its section;
- it is under `group-notes`, but its group has no note (it would fail);
- the same page is filed twice.

These are warnings. Overriding a rule on purpose is fine. `lint` exits 1 when it finds something.

## Rules: how tabs are guessed

Rules live in the `category_rules` list:

```json
{ "category": "movie", "why": "film page", "url_regex": "letterboxd\\.com/film/" }
{ "category": "show", "domains": ["imdb.com"], "url_regex": "/title/tt\\d+", "title_regex": "TV (Mini[ -])?Series" }
{ "category": "read", "why": "paper", "auto": true, "domains": ["arxiv.org"] }
{ "category": "unsorted", "domains": ["docs.google.com"] }
```

How a rule matches:

- A rule names a `category` and any of these conditions:
  - `domains`: a substring of the hostname;
  - `url_regex`: case-insensitive;
  - `title_regex`: case-insensitive;
  - `page`: page labels (see [Page labels](#page-labels-off-by-default)).
- If a rule lists several conditions, all of them must match.
- `why` is shown by `collect --dry-run`.
- `"auto": true` lets the scheduled run send matches without review.

Rules are evaluated in this order:

1. `skip` rules.
2. Site roots such as `https://example.com/` become bookmarks: a place you go back to, not a thing you finish. This applies only if a `bookmark` category exists. Turn it off with `"bookmark_bare_domains": false`.
3. Every other hand-written rule, in file order. The first match wins. An `unsorted` rule above a broad rule carves out an exception to it.
4. Learned rules.
5. Anything still unmatched goes to `unsorted`.

If the tab is in a mapped Tab Group, the group then decides, using the guess as described in [Tab Groups decide](#tab-groups-decide).

The starting rules cover the main media sites:

| Category | Pages recognized |
|---|---|
| `movie` | IMDb titles, Letterboxd films, TMDB and Trakt movies |
| `show` | IMDb TV series, TMDB and Trakt shows, MyAnimeList and AniList anime |
| `manga` | MyAnimeList and AniList manga, MangaDex, MangaUpdates |
| `book` | Goodreads, Open Library, StoryGraph |
| `game` | Steam, Backloggd, IGDB, HowLongToBeat |

None of the media rules are automatic.

## Running on a schedule

```bash
./bin/tab-triage schedule install --weekly "sun 09:00"   # or --daily 18:30, or --weekly "mon,thu 18:30"
./bin/tab-triage schedule run-now                         # once, at the Mac, to answer permission prompts
./bin/tab-triage schedule show
./bin/tab-triage schedule remove
```

The schedule runs `tab-triage auto` through launchd, macOS's job scheduler. If the Mac is asleep at the scheduled time, the job runs when it wakes. If the Mac is shut down, that run is skipped. Each `auto` run:

1. collects new tabs into the triage file, keeping your edits;
2. immediately sends tabs matched by `"auto": true` rules, keeping tabs open;
3. lists what it sent under `## sent automatically` at the bottom of the triage file, so you can spot a bad rule. The list is cleared on the next `apply`;
4. shows a notification such as "14 tabs to sort, 6 sent automatically".

Afterwards:

- You still review the file and run `apply` yourself.
- With [terminal-notifier](https://github.com/julienXX/terminal-notifier) installed (`brew install terminal-notifier`), clicking the notification opens the triage file.
- Output goes to `~/Library/Logs/tab-triage.log`.
- Only one run happens at a time.

Mark a rule `auto` only if you would never move its tabs. The starting config marks six:

- login and checkout pages, search results, and web apps (all go to skip);
- papers (read);
- Q&A sites (note);
- a few shops (bookmark).

**Permissions for the schedule.** launchd starts python3 directly, so the job does not inherit your terminal's permissions.

1. `schedule install` prints the python3 path. Add that path under Full Disk Access.
2. Run `schedule run-now` while you are at the Mac, and click Allow on the "wants to control Safari" prompts.

**Unverified:** which binary macOS asks about can differ between macOS versions. If manual runs work but the scheduled run logs permission errors, that is the cause.

## Learning from your corrections

Each time `apply` sends a tab, the tool records the site, its guess, and where you put the tab. A site becomes a learned rule once you have put at least 3 of its tabs in the same section and that is at least 80% of your choices for the site. This works for every category, media ones included, except `group-notes`, which depends on the tab's group rather than its site.

- Learned rules only change the guess you review. They never send tabs automatically.
- Hand-written rules come first. If you keep overriding one, `status` lists it under "Rules you keep overriding".
- The rules adjust themselves. If you start sorting a site differently, its share drops below 80% and the learned rule goes away.
- `tab-triage forget seriouseats.com` deletes what was learned about one site.
- Tune the thresholds with `"learn": {"min_count": 3, "min_share": 0.8}`, or turn learning off with `"enabled": false`.

## Page labels (off by default)

`status` reports how many recent tabs matched no rule and how often you change the guesses, and suggests page labels when either stays high. To turn them on:

```json
"page_hints": "unsorted"
```

With labels on, `collect` downloads each unsorted tab's page. It reads the labels sites put in their own HTML for search engines and link previews, and adds each one to the tab's line as a tag:

| Tag | Meaning |
|---|---|
| `page:article`, `page:recipe`, `page:product`, `page:video`, `page:software`, `page:event`, `page:course`, `page:qa`, `page:podcast`, `page:pdf` | What the page says it is |
| `page:movie`, `page:show`, `page:game`, `page:book`, `page:comic` | Media pages |
| `page:feed` | The site publishes an RSS or Atom feed |
| `read:12min` | Rough reading time |

Labels do not move tabs unless a rule uses them. The starting config has four that do:

- `page:movie` goes to movie;
- `page:show` goes to show;
- `page:game` goes to game;
- `page:book` goes to book.

`"all"` labels every new tab, not just unsorted ones. `page_hints_max` (default 150) caps how many pages one run downloads.

## Where tabs come from

| Source | How it is read | Permission |
|---|---|---|
| Every open window on this Mac | `scripts/export_all_windows.applescript` | Automation |
| Tab Groups, including closed ones | `SafariTabs.db` (`sources.tab_groups.method: "db"`) | Full Disk Access |
| Tab Groups, fallback | Clicks each name in `sources.tab_groups.names` (`method: "gui"`) | Accessibility |
| iPhone / iPad / other Macs | `CloudTabs.db` (iCloud Tabs) | Full Disk Access |

Each database is copied to a temporary folder before it is read, so Safari's own files are never opened. The copy is deleted afterwards. A source that fails prints a warning, and the other sources still run.

Two limits on closing tabs:

- Review uses snapshot evidence and supplies no live tab identity or closure approval.
- Categories with `close_tab: false` and domains in `close_tabs_keep_domains` stay out of review readiness.

**Unverified:** Apple does not document either database. The readers check for the tables and columns they expect. If Safari has changed them, the reader prints the schema it found and skips that source. To see the real schemas:

```bash
mkdir -p /tmp/tab-triage-spike && cp ~/Library/Containers/com.apple.Safari/Data/Library/Safari/{SafariTabs,CloudTabs}.db* /tmp/tab-triage-spike/
sqlite3 /tmp/tab-triage-spike/SafariTabs.db .schema
sqlite3 /tmp/tab-triage-spike/CloudTabs.db .schema
```

## Other settings

Every key in `config/rules.json` is optional. A file with only `category_rules` works and uses the four basic categories: read, note, bookmark and skip.

| Key | Default |
|---|---|
| `vault_path` | `~/Library/Mobile Documents/iCloud~md~obsidian/Documents/Wintermute` |
| `triage_file` | `~/Documents/tab-triage/triage.md` |
| `ledger` | `~/.tab-triage/ledger.db` |
| `throttle_ms` | `50`. Pause between GoodLinks saves; raise it if GoodLinks drops items |
| `group_tag_format` | `"tg/{group}"`. Tag added to tabs from a Tab Group |
| `bookmark_bare_domains` | `true` |
| `auto_route` | `true` |
| `close_tabs` | `false`. Legacy setting; this version has no closing command |
| `close_tabs_keep_domains` | `[]` |
| `learn` | `{"enabled": true, "min_count": 3, "min_share": 0.8}` |
| `page_hints` | `"off"`. Or `"unsorted"`, `"all"` |
| `page_hints_max` | `150` |
| `sources` | windows on; Tab Groups via `db`; iCloud Tabs on. `exclude` (group names) and `exclude_devices` filter sources. This Mac is always excluded from iCloud Tabs |
| `skip_url_prefixes`, `skip_url_regex` | Dropped before triage: non-web schemes and localhost |
| `domain_tags`, `keyword_tags` | Topic tags added to lines (e.g. github -> `dev`) |
| `group_map` | `{}`. Tab Group name -> category or note (see [Tab Groups decide](#tab-groups-decide)) |

## Privacy

- **Network.** Nothing is sent anywhere, except to the destinations you configure and, if you turn them on, page labels. Page labels make plain requests for pages you already had open, with no cookies, so logged-in pages are seen logged out.
- **GoodLinks syncs through iCloud.** Anything in a category that sends to GoodLinks ends up on Apple's servers. Keep sensitive URLs out with `skip_url_prefixes` or `skip_url_regex`, for example `"[?&](token|key|secret|password|auth)="`, or with a `skip` rule.
- **No undo in GoodLinks.** Saves can't be undone in bulk, so run `apply --dry-run` (and `auto --dry-run`) first.
- **Accessibility permission is broad.** It lets the terminal control any app. Only the `gui` Tab Group fallback needs it.
- **Dry runs print your tabs.** Dry-run output lists tab URLs and titles, so it will appear in any terminal log or recording.

## Troubleshooting

- **A source shows `error` in the collect report.** The warning above the report says why. Usually Full Disk Access is missing, or the Safari database schema is different (see [Where tabs come from](#where-tabs-come-from)).
- **"Error in rules.json: categories[...]".** A category or destination is malformed. The message names the field.
- **GoodLinks saves go missing.** Raise `throttle_ms`. Check that GoodLinks responds with `open "goodlinks://x-callback-url/save?quick=1&url=https%3A%2F%2Fexample.com"`.
- **The scheduled run fails but manual runs work.** It's a permissions problem; see [Running on a schedule](#running-on-a-schedule).
- **"Another tab-triage run is in progress".** The scheduled run and a manual command overlapped. Wait a minute and retry.
- **Edits to the triage file seem lost.** If the scheduled run writes the file while you have it open with unsaved changes, saving overwrites the tabs it added. They come back on the next run.

## Files and tests

```
bin/tab-triage                        the command
lib/core.py                           URLs, tags, markdown escaping, GoodLinks save
lib/collect.py                        windows, Tab Groups and iCloud Tabs readers
lib/review.py                         read-only archive evidence and occurrence-preserving manifests
lib/classify.py                       rules -> guessed category
lib/destinations.py                   destination types and config checks
lib/groups.py                         Tab Group mapping and the check section
lib/route.py                          sending a batch; the ledger
lib/triage.py                         triage file render and parse
lib/learn.py                          learned rules and sorting statistics
lib/hints.py                          page labels
lib/schedule.py, lib/notify.py        launchd job and notification
scripts/export_all_windows.applescript, select_tab_group.applescript
config/rules.json                     categories, rules and settings
tests/                                python3 -m unittest discover -s tests
```

The tests replace `osascript`, `open` and `launchctl` with fakes, and serve test pages from a local web server. They run on Linux and macOS, and never touch Safari, GoodLinks or the internet.
