# AsOf Ledger

Rebuild training examples using only feature revisions available at prediction time. This Python CLI indexes unsorted JSON Lines in a temporary SQLite database and streams one enriched row per prediction.

## Try it

Use Python 3.11 or later with SQLite. Run these commands from the repository root. No packages or services are required.

    python ledger.py examples/history.jsonl examples/predictions.jsonl --feature orders --feature promo > training.jsonl
    python -m unittest -v

A shop reported 10 orders at 08:00. A correction to 12 became visible at 09:10. The 09:00 update with 15 orders arrived at 09:20. The sample yields 10 at 08:30, 12 at 09:15 and 15 at 09:20. An ordinary event-time join would pick 12 and 15 for the first two predictions.

## Input contract

- Each history row needs string entity and feature identifiers, event_at, available_at and a JSON value. Use null to clear a feature. Availability cannot precede the event. Duplicate revisions with identical keys and timestamps are rejected.
- Each prediction needs a unique string id, a string entity and predict_at. Additional fields such as labels are preserved under prediction.
- Supply ISO timestamps with an explicit offset or Z and up to six fractional digits. Timestamps are compared in UTC. Use the time a value first became readable as available_at. An overwritten snapshot cannot reconstruct lost revisions.

The join selects the newest event at or before the prediction, considering only revisions already available. Ties go to the latest available revision. A clear blocks fallback. Set --ttl 3600 to expire values older than one hour by event time.

## Audit in CI

Repeat --feature for each column. The features object contains values or null. The audit object explains each selection with joined, expired, cleared, missing or unavailable. A late_revision flag means that ignoring availability would select a revision from the future, even if its value happened to be identical. Keep the audit out of model inputs because it uses hindsight.

Counts go to stderr. The default exit code is 0 on success. Add --fail-on-late to exit 1 after writing the safe rows when any late revision is detected. Input and storage errors exit 2. Discard partial output on error. Allow temporary disk space for history and prediction IDs.
