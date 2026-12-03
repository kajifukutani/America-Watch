# Document Hunter

Run from the repository root with `python3 document_hunter/monitor.py`. The first successful scan of an endpoint establishes a baseline. Later scans detect newly observed links. Discovery time and publication time are separate concepts.

The development smoke test on `dev/document-hunter` restores and persists `document_hunter/state.json` on `data/document-hunter`. Its summary reports BOT health after the tests, scan, and persistence steps. Internal errors fail the job. Coverage is `OK` when all sources produce government links, `DEGRADED` when some do, and `FAIL` when none do. Partial coverage leaves the job successful. The JSON report records failed endpoints, the last successful observation, and sources needing follow-up. Coverage measures link extraction and may include navigational links.

RSS and Atom scans use item links. RSS, Atom, and supported JSON results can include titles and source publication dates for newly discovered entries. Missing publication dates are reported as null.

## Running in GitHub Actions

Development pushes to `dev/document-hunter` run the monitor. Once this workflow
is present on the default branch (`main`), GitHub Actions schedules scans each
hour at minute 17 UTC. Scheduled scans use the default branch's code. Manual
dispatch accepts either `main` or `dev/document-hunter` after GitHub enables the
workflow on the default branch. Scheduled runs are best effort and GitHub may
delay or skip executions.

All runs share the same concurrency group and update
`data/document-hunter:document_hunter/state.json` using a regular, non-forced
push. This job uses the repository workflow token with `contents: write` for
that push. This permission is repository-wide. The workflow scans public
sources and stores monitoring history.

HTML scans drop same-page links and ordinary links within semantic navigation and
footer elements. File extensions, document media types, and download attributes
identify document candidates. Candidate titles come from the link text if present.
URL comparison ignores fragment, host case and the default HTTPS port. It
preserves path case and query parameters. Previously recorded aliases remain
known across an agency's endpoints and are consolidated when seen again.

Each scan also checks up to 12 currently visible document candidates, starting
with those whose previous attempt was oldest. It streams complete responses up
to 5 MB, checks for a PDF or ZIP signature (including ZIP-based Office files),
and stores SHA-256 and attempt/verification times in the agency's history.
Files are never saved or unpacked. The JSON report distinguishes the first
verified hash, unchanged bytes, changed bytes, and errors. A failed check keeps
the last verified hash. Large files and candidates deferred to later runs are
outside the current comparison. The byte comparison can detect metadata-only
changes, and does not assess whether a change is newsworthy.

## Shared document records

The data branch stores each agency's observed document candidates in its
`documents` map in `document_hunter/state.json`. The map key is `url-sha256:`
followed by the lowercase hex SHA-256 of the UTF-8 canonical document URL.
Use the same ID across agencies and tools when they refer to the same canonical
URL. The record's separate `content_hash` represents the latest verified bytes.
A landing page and a separately addressed file have distinct URL identities.

Run `python3 document_hunter/monitor.py --document-id 'https://example.gov/report.pdf'`
to look up an ID offline. The scan also includes IDs in hash checks and lists
IDs for newly discovered candidates. Existing timestamps and hashes are reused
when candidates appear in a scan. A missing publication date stays null until
a source supplies it. Importance starts null, editorial verification starts
`unverified`, and publication status starts `unpublished`. A verified byte
change resets editorial verification and preserves publication history.

## Complementary monitoring

Each completed scan saves `document_hunter/coverage.json` on the data branch in
the same commit as `state.json`. Use `checked_at` and
`coverage.follow_up_sources` to prioritize official sources that need a
complementary check. The per-agency coverage entries identify acquisition
failures and the last successful scan. Coverage reflects link extraction.
Treat a missing snapshot or one older than two hours as stale while running an
hourly schedule. During development, a stale snapshot is expected between runs.
Use the persisted document IDs to reconcile candidates. Write-back from ChatGPT
and editorial publication are outside this handoff.

The scheduled workflow uses `--primary-only` to scan ten
agencies: White House, House Oversight, GAO, DOJ, Federal Register, FBI Vault,
CIA Reading Room, National Archives, SEC, and CDC. The other endpoints remain
available for development scans without the option. The coverage snapshot lists
sources outside the scheduled scope separately from acquisition failures.

CDC monitoring uses the current MMWR publication page. Only report article
links are tracked. The site’s `s_cid` campaign parameter is ignored for those
links, and the publication date is left unknown until the source is checked.

If the CDC site cannot be fetched, the scan uses the National Library of
Medicine’s PubMed index for MMWR. Indexing may lag CDC publication.

The National Archives’ UAP Record Group 615 page is a separate acquisition
source within the same agency. It tracks catalog identifiers listed by the
collection. The initial scan establishes a baseline of existing identifiers.
A new listing is a review candidate, and the catalog date and underlying
record must be checked before treating it as a new official release.

Epstein-related monitoring checks the Justice Department’s public disclosures
index and the House Oversight Committee’s public search results. It records
collection links, official release and report pages, and public congressional
correspondence. It does not crawl the individual files in the disclosure sets.
A newly observed index entry can be an addition of older material; verify
publication dates and provenance before reporting it as a new release.
