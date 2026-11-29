# Handoff: tab-triage (Safari tab triage)

Session date: 2026-11-29. Paste this into the new session as its first message.

## Goal

Z keeps everything in Safari tabs: loose windows, 27 Tab Groups, and iPhone/iPad tabs. The goal is to get them out of Safari and into the right places: GoodLinks for reading, Obsidian notes, Safari bookmarks, and a media inbox for movies, shows, manga, books and games. Every step should keep a human review point, and the boring parts should be automated.

## Repos and state

All work is merged. There are no open PRs.

| Repo | Role | Merged PRs |
|---|---|---|
| zaherkarp/safari2goodlinks | The tool, now named tab-triage. **The GitHub repo itself has not been renamed yet.** Z must do that in Settings | #7, #8, #10, #11 (#9 was Z's own fix) |
| zaherkarp/wintermute | Obsidian vault (personal). Notes about the tool | #37, #39, #51, #52 |
| zaherkarp/deterministic-media-metadata-generator | `enrich_media.py`, which reads the media inbox the tool writes | none (read only) |

Development branch in every repo: `claude/optimistic-lamport-oddapg`. Each merged PR's branch has to be restarted from `main` before new work. See the gotchas below.

## What the tool does

```
collect -> triage.md (Z moves lines between sections) -> apply
auto    = collect + send tabs matched by "auto" rules + close them + notify   (launchd schedule)
```

Commands: `bin/tab-triage collect | apply | auto | status | lint | forget SITE | schedule install|remove|run-now|show`. Each one has a `--dry-run` where it makes sense.

### Sources
- Every open window, through `scripts/export_all_windows.applescript`.
- Tab Groups, from `SafariTabs.db` (`method: "db"`), with a fallback that clicks through the sidebar (`method: "gui"`).
- iPhone/iPad tabs, from `CloudTabs.db`.

Each database is copied to a temp folder before it is read.

### Categories and destinations
Categories are config (`"categories"` in `config/rules.json`). Each category lists destinations of these types:
- `goodlinks`
- `list`: a dated block appended to a note
- `media_list`: lines under `## SECTION` / `### Subsection`, in the exact format `enrich_media.py` parses
- `safari_bookmarks`: an HTML file for Safari's import
- `group_list`: one note per Tab Group

The current categories are read, note, bookmark, movie, show, manga, book, game, group-notes and skip. There are also two reserved holding sections, `unsorted` and `check`.

### Tab Groups decide (`group_map`)
- Strict categories:
  - `to read` goes to read;
  - `to watch` goes to movie, show or read;
  - `to manga` goes to manga;
  - `games to try` goes to game.

  A tab whose URL rule disagrees with its group goes to `check`, with a `looks-like:` tag.
- Notes, written through `group-notes`:

  | Group | Note |
  |---|---|
  | keebs | `keyboards/Keebs tabs.md` |
  | kiddos | `kiddos/Kiddos tabs.md` |
  | cook | `recipes/Cook tabs.md` |
  | careering | `Career/Careering tabs.md` |
  | bags and containers | `gear/Bags and containers tabs.md` |
  | claude | `llm/Claude tabs.md` |
  | obsidian | `knowledge-mgmt/Obsidian tabs.md` |
  | learning | `education/Learning tabs.md` |
  | home dashboard | `projects-hardware/Home dashboard tabs.md` |
  | dad site stuff | `projects-software/Dad site stuff tabs.md` |
  | exploring cli | `projects-software/Exploring cli tabs.md` |
  | harness | `projects-software/Harness tabs.md` (a guess) |
  | design | `tabs/Design tabs.md` |
  | apps to try | `tabs/Apps to try.md` |
  | blog ideas | `writing/Thalia persona.md` (a default; see open items) |
  | gifts | `people/gifts.md` (a default) |

- Unmapped, so sorted per tab: phone dump, val, spendthrift, social, reddit sales, music cleaning, ereader.

### Other behavior
- **Rules:** skip rules first, then the site-root rule (bare domain means bookmark), then hand-written rules, then learned rules, then unsorted. After that, a matching group mapping makes the final decision.
- **Learning:** once at least 3 tabs from one site have been sorted the same way, with an 80% or higher share, the site becomes a learned rule. Rules are recomputed from the ledger every run. Learned rules never auto-send, and group-notes decisions are excluded.
- **Closing:** routed tabs in open windows are closed. Skip tabs are never closed, and closing can be set per category with `close_tab`. Tabs on other devices and in closed groups can't be closed. The tool can't delete Tab Groups; Z deletes them by hand.
- **Page labels** (`page_hints`): off by default. When on, the tool reads JSON-LD and og:type and adds soft tags such as `page:movie`. `status` suggests turning them on when the unsorted share stays high.
- **State:** `~/.tab-triage/ledger.db`, holding the routed, guesses, decisions and runs tables. The triage file is `~/Documents/tab-triage/triage.md`.

### Code layout
```
bin/tab-triage           CLI
lib/core.py              URLs, tags, markdown escaping, GoodLinks save
lib/collect.py           readers (windows, SafariTabs.db, CloudTabs.db), close tabs
lib/classify.py          rules -> Guess(category, why, auto)
lib/groups.py            group_map, check section
lib/destinations.py      destination writers + config validation
lib/route.py             route_batch, Ledger
lib/triage.py            triage file render/parse
lib/learn.py, hints.py, schedule.py, notify.py
tests/                   68 tests; fakes for osascript/open/launchctl; local HTTP server
```

Run the tests with `python3 -m unittest discover -s tests`. They pass on Python 3.13 and 3.9 (macOS ships 3.9; uv can install it here: `uv python install 3.9`).

## Not verified: nothing has ever run on a Mac

1. **Safari database schemas.** The readers in `lib/collect.py` assume these layouts:
   - `SafariTabs.db`: a table `bookmarks` with `id, parent, title, url`, and optionally `hidden, deleted, order_index`. A group is a row with a title and no URL; its tabs are child rows (`parent` = group id) that have a URL.
   - `CloudTabs.db`: `cloud_tabs(title, url, device_uuid[, position])` and `cloud_tab_devices(device_uuid, device_name)`.

   On a schema mismatch the readers raise a clear error listing the schema they found. **Z was just asked to run these and paste the output:**
   ```
   mkdir -p /tmp/tab-triage-spike
   cp ~/Library/Containers/com.apple.Safari/Data/Library/Safari/SafariTabs.db* /tmp/tab-triage-spike/
   cp ~/Library/Containers/com.apple.Safari/Data/Library/Safari/CloudTabs.db* /tmp/tab-triage-spike/
   sqlite3 /tmp/tab-triage-spike/SafariTabs.db .schema
   sqlite3 /tmp/tab-triage-spike/CloudTabs.db .schema
   ```
   If the paths are wrong, `find ~/Library -name 'SafariTabs.db' -o -name 'CloudTabs.db'` locates the files. Terminal needs Full Disk Access.

   When the output arrives, compare it against the readers. If it differs, fix `from_tab_groups_db` / `from_icloud` and the fixture builders in `tests/helpers.py` (`make_safaritabs_db`, `make_cloudtabs_db`).
2. **AppleScript** (`export_all_windows`, `close_tabs`, `select_tab_group`) has never been run. Whether pinned tabs can be closed is unknown.
3. **launchd permissions:** which binary macOS attributes the Automation and Full Disk Access requests to is unclear. `schedule install` prints the python3 path to grant.

## Open items for Z
- Rename the GitHub repo to `tab-triage`, then pull on the Mac and pull the vault into iCloud.
- Send the two schema outputs (above).
- Confirm two `group_map` guesses: harness (`projects-software/`), and whether a "Thalia persona" note already exists somewhere in iCloud. It was not found in any repo.
- Then run `bin/tab-triage collect --dry-run`, followed by `schedule install --weekly "sun 09:00"` and `schedule run-now` at the Mac.

## Gotchas learned this session
- **Vault `log.md` conflicts on every PR.** The vault's daily backup moves `main`. The fix:
  1. Merge `main` into the branch.
  2. `git checkout origin/main -- log.md`
  3. `./scripts/build-log.sh --force`
  4. `./scripts/build-log.sh --check`, and confirm the entry count equals the number of `log/` files.

  `scripts/regen.sh`, which CLAUDE.md says to run, skips the rebuild when no log entry file is newer than `log.md`. That silently dropped an entry once, which is why `--force` matters.
- **Vault PRs are squash-merged; safari2goodlinks PRs use merge commits.** After a squash, restart the branch from `origin/main`. Force-push is blocked by permissions. Instead, merge the old remote branch head into the restarted branch so the push is a fast-forward, then check that the diff against `main` is only the new changes. That merge once re-added a stale duplicated section, which had to be removed.
- **Vault rules** (from `wintermute/CLAUDE.md`):
  - stage explicit paths only;
  - one `scripts/log-append.sh` entry per operation, and never hand-edit `log/` or `log.md`;
  - run `link-check.py --block-severity HIGH` and `vault-health.py --gate` before commits, because the pre-commit hook isn't wired in this container;
  - keep this vault personal and separate from `bha-vault`.
- **`enrich_media.py` format.** A media line must be exactly `- [Title](url)`: nothing after it, and no `]` inside the title. Every non-heading line inside a section becomes an item. `### X` sets topic X for the items below it, so plain items must go above the first `###`.
- **Codex reviews** each PR automatically. All its reviews this session found nothing.
- **No CI** runs on PRs in either repo.

## Z's preferences
- Plain, succinct text with sparse formatting: no em dashes, no rhetorical questions.
- Code annotated heavily.
- Ask clarifying questions when something is unclear.
- One thing at a time; no unprompted analysis.
