# Document Hunter

Run from the repository root with `python3 document_hunter/monitor.py`. The first successful scan of an endpoint establishes a baseline. Later scans detect newly observed links. Discovery time and publication time are separate concepts.

The development smoke test on `dev/document-hunter` restores and persists `document_hunter/state.json` on `data/document-hunter`. Its summary reports BOT health after the tests, scan, and persistence steps. Internal errors fail the job. Coverage is `OK` when all sources produce government links, `DEGRADED` when some do, and `FAIL` when none do. Partial coverage leaves the job successful. The JSON report records failed endpoints, the last successful observation, and sources needing follow-up. Coverage measures link extraction and may include navigational links.

RSS and Atom scans use item links. RSS, Atom, and supported JSON results can include titles and source publication dates for newly discovered entries. Missing publication dates are reported as null.

The smoke test runs on development pushes. Hourly scheduling, downloads of documents, article publication, and social posting are outside the smoke test.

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
