# Verified cleanup acceptance contract

Accepted scope, 2026-12-01: make closure opt-in, verify saved destinations,
and export a review manifest without merging tab occurrences.

- Ordinary `apply` and scheduled `auto` leave every tab open, including when
  an older rules file enables `close_tabs`. Closing requires interactive
  `apply --close-tabs` and a separate approval for each eligible live tab.
- A routed ledger entry alone never proves an archive exists. File
  destinations must contain the expected saved URL when written and again
  when reviewed. GoodLinks URL-scheme acceptance remains unverified.
- Existing ledger data stays intact. Read-only review does not create or
  migrate the ledger, send links, or edit destination files.
- The JSON review manifest preserves full source URLs, query strings,
  fragments, and separate occurrences, with a unique manifest-local ID per
  occurrence. It records evidence and pending reasons. Snapshot rows never
  contain a live target or permission to close.
- Opt-in closure considers only the front Safari window. Before each close,
  recheck the destination, full ordered window inventory, target URL and
  title, and window ID. Duplicate URLs, held items, and the last tab stay
  open. Require the user to confirm that the exact tab has no unsaved work.
- Verify the resulting inventory. Stop on changed state, cancellation,
  timeout, or uncertain results; never retry a stale index. Safari does not
  expose an atomic compare-and-close operation, so concurrent changes still
  require a disposable-tab runtime test before real cleanup.
- Group reports describe verified archive links and pending work; they do
  not certify that a live group is safe to delete. Group deletion stays manual.

Validation must cover legacy ledgers, default and scheduled runs, missing
or changed file evidence, GoodLinks requests, fragment differences, duplicate
occurrences, per-tab approval, stale inventory and uncertain closure. Existing
tests must still pass. Do not close real tabs while implementing this change.

A temporary Safari extension and its disposable three-tab runtime test follow
this change. This PR does not install an extension or claim verified-live
Safari behavior.
