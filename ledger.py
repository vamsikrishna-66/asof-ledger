"""Reconstruct historical feature values using event time and availability time."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory


def instant(value):
    if not isinstance(value, str):
        raise ValueError("expected a timestamp string")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})", value):
        raise ValueError("expected ISO timestamp with offset and at most six fractional digits")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("timestamp needs a UTC offset")
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def field(row, key):
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"expected a nonempty string for {key}")
    return value


def reject_constant(value):
    raise ValueError(f"invalid JSON number {value}")


def records(path):
    with path.open(encoding="utf-8") as stream:
        for line, text in enumerate(stream, 1):
            if not text.strip():
                continue
            try:
                row = json.loads(text, parse_constant=reject_constant)
                if not isinstance(row, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as exc:
                raise ValueError(f"{path}:{line}: {exc}") from exc
            yield f"{path}:{line}", row


def load(db, path):
    db.execute("""CREATE TABLE history (
        entity TEXT, feature TEXT, event TEXT, available TEXT, payload TEXT,
        PRIMARY KEY(entity, feature, event DESC, available DESC)
    ) WITHOUT ROWID""")
    with db:
        for source, row in records(path):
            try:
                event = instant(row.get("event_at"))
                available = instant(row.get("available_at"))
                if available < event:
                    raise ValueError("availability precedes event")
                if "value" not in row:
                    raise ValueError("missing value (use null to clear a feature)")
                payload = json.dumps(row["value"], allow_nan=False)
                db.execute("INSERT INTO history VALUES (?,?,?,?,?)",
                           (field(row, "entity"), field(row, "feature"), event, available, payload))
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"{source}: ambiguous duplicate revision") from exc
            except (ValueError, OverflowError) as exc:
                raise ValueError(f"{source}: {exc}") from exc


def lookup(db, entity, feature, cutoff, ttl):
    args = (entity, feature, cutoff)
    # An event-only join is the counterfactual. Never emit its payload.
    naive = db.execute("""SELECT event, available FROM history
        WHERE entity=? AND feature=? AND event<=?
        ORDER BY event DESC, available DESC LIMIT 1""", args).fetchone()
    result = db.execute("""SELECT event, available, payload FROM history
        WHERE entity=? AND feature=? AND event<=? AND available<=?
        ORDER BY event DESC, available DESC LIMIT 1""", (*args, cutoff)).fetchone()
    audit = {"late_revision": bool(naive and naive[1] > cutoff)}
    if result is None:
        return None, dict(audit, status="unavailable" if naive else "missing")
    event, available, payload = result
    audit.update(event_at=event, available_at=available)
    age = datetime.fromisoformat(cutoff) - datetime.fromisoformat(event)
    if payload == "null":
        return None, dict(audit, status="cleared")
    if ttl is not None and (age.days * 86400 + age.seconds, age.microseconds) > (ttl, 0):
        return None, dict(audit, status="expired")
    return json.loads(payload), dict(audit, status="joined")


def join(db, path, features, ttl):
    db.execute("CREATE TABLE seen (id TEXT PRIMARY KEY)")
    for source, row in records(path):
        try:
            key = field(row, "id")
            entity = field(row, "entity")
            cutoff = instant(row.get("predict_at"))
            db.execute("INSERT INTO seen VALUES (?)", (key,))
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"{source}: duplicate prediction id") from exc
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{source}: {exc}") from exc
        values, audit = {}, {}
        for feature in features:
            values[feature], audit[feature] = lookup(db, entity, feature, cutoff, ttl)
        yield dict(prediction=row, features=values, audit=audit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path)
    parser.add_argument("predictions", type=Path)
    parser.add_argument("--feature", action="append", required=True, dest="features")
    parser.add_argument("--ttl", type=int, help="maximum age in seconds, inclusive")
    parser.add_argument("--fail-on-late", action="store_true")
    args = parser.parse_args()
    if args.ttl is not None and args.ttl < 0:
        parser.error("TTL must be nonnegative")
    if len(set(args.features)) != len(args.features) or any(not f.strip() for f in args.features):
        parser.error("feature names must be nonempty and unique")
    counts = Counter(predictions=0, late_revisions=0)
    try:
        with TemporaryDirectory() as temp:
            db = sqlite3.connect(Path(temp) / "ledger.db")
            try:
                load(db, args.history)
                for output in join(db, args.predictions, args.features, args.ttl):
                    print(json.dumps(output, allow_nan=False))
                    counts["predictions"] += 1
                    for meta in output["audit"].values():
                        counts[meta["status"]] += 1
                        counts["late_revisions"] += meta["late_revision"]
            finally:
                db.close()
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(counts, sort_keys=True), file=sys.stderr)
    return int(args.fail_on_late and counts["late_revisions"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
