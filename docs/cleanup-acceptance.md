# Archive evidence and read-only review acceptance contract

Revised scope, 2026-12-01: verify destination links, record evidence locations
in `archives`, and export a read-only manifest without merging occurrences.

- `close_tabs` defaults to false. Ordinary `apply` and scheduled `auto` leave
  every tab open, including with an older `close_tabs: true` setting. This
  PR contains no closing command, Safari bridge or `closure_reviews` table.
  The old URL-only bulk closer stays deleted.
- A routing entry does not prove storage. File destinations must contain
  each exact saved URL after writing and at review time. Media deduplication
  preserves different fragments; rerouting an identical full saved URL does
  not add another line or enter a failure/retry loop.
- Duplicate group-note occurrences may use any exact saved link in a file
  recorded for that URL or a configured note for its snapshot occurrences.
  Reconstruct candidate note paths with the historical collection key, then
  compare the full saved URL exactly. Do not scan the vault or add unrelated
  files as evidence. Re-recording merges all artifact records for a URL.
- GoodLinks acceptance remains unverified. An owner may explicitly record
  a category `archive_attestation` with author, timestamp, routing cutoff
  and explanation. Only known exact-URL requests at or before that cutoff
  qualify. Invalid or absent attestations, unknown routing times and later
  requests remain pending. No real attestation is set by this implementation.
- The manifest and `groups` distinguish `verified`, `attested`, `legacy` and pending
  evidence. Attestation never becomes storage confirmation and cannot
  replace missing file evidence in a category with several destinations.
- Legacy bookmark routes with no recorded export path get their own count
  when their other destinations verify. They remain unverified and ineligible;
  another missing file still makes the row pending. Do not guess dated
  filenames or scan Downloads. Keep the missing artifact receipt explicit.
- Verification means a link exists in the destination file now. Clearing
  media inbox lines after `enrich` makes those tabs pending again. Enriched
  output notes are not checked. State this in README and `groups` output.
- Existing ledger data stays intact. `review` and `groups` neither create
  nor migrate the ledger, send links, edit destinations or control Safari.
- Preserve full URLs, query strings, fragments and every snapshot occurrence,
  with a distinct manifest-local ID. Neither a manifest nor a group report
  approves deletion or supplies a live tab identity.

Run `python3 -m unittest discover -s tests`. Demonstrate that each new
regression test fails without its change, then passes with the revision.
Use only Python stdlib. Do not close tabs or merge the PR.

Any closure implementation follows a disposable three-tab runtime test in a
separate PR. Live Safari and GoodLinks storage remain unverified here.
