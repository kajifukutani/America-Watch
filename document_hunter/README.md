# Document Hunter

Run from the repository root with `python3 document_hunter/monitor.py`. The first successful scan of an endpoint establishes a baseline. Later scans detect newly observed links. Discovery time and publication time are separate concepts.

The development smoke test on `dev/document-hunter` restores and persists `document_hunter/state.json` on `data/document-hunter`. Its summary reports BOT health after the tests, scan, and persistence steps. Internal errors fail the job. Coverage is `OK` when all sources produce government links, `DEGRADED` when some do, and `FAIL` when none do. Partial coverage leaves the job successful. The JSON report records failed endpoints, the last successful observation, and sources needing follow-up. Coverage measures link extraction and may include navigational links.

RSS and Atom scans use item links. RSS, Atom, and supported JSON results can include titles and source publication dates for newly discovered entries. Missing publication dates are reported as null.

The smoke test runs on development pushes. Hourly scheduling, downloads of documents, article publication, and social posting are outside the smoke test.
