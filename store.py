"""Thread-safe, atomic local run and reviewer-feedback storage."""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
RUNS_PATH = DATA_DIR / "runs.json"
PROFILES_PATH = DATA_DIR / "profiles.json"
BATCHES_PATH = DATA_DIR / "batches.json"
SUPPRESSIONS_PATH = DATA_DIR / "suppressions.json"
_lock = threading.RLock()


def _database_url() -> str:
    value = (os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or os.environ.get("NEON_DATABASE_URL") or "").strip()
    if not value and os.environ.get("VERCEL") == "1":
        raise RuntimeError("DATABASE_URL is required on Vercel; local JSON files are not durable there.")
    return value


def _using_postgres() -> bool:
    return bool(_database_url())


def _connect_db():
    """Open the shared Postgres store used by serverless deployments."""
    import psycopg

    connection = psycopg.connect(_database_url())
    connection.execute("""
        CREATE TABLE IF NOT EXISTS signaldesk_documents (
            kind TEXT NOT NULL,
            id TEXT NOT NULL,
            payload JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (kind, id)
        )
    """)
    connection.execute("CREATE INDEX IF NOT EXISTS signaldesk_documents_kind_created ON signaldesk_documents (kind, created_at DESC)")
    return connection


def _db_lock(connection) -> None:
    # Serialize read/modify/write operations across concurrent Vercel instances.
    connection.execute("SELECT pg_advisory_xact_lock(1396980811)")


def _db_list(connection, kind: str, limit: int | None = None) -> list[dict]:
    sql = "SELECT payload FROM signaldesk_documents WHERE kind = %s ORDER BY created_at DESC"
    params: tuple = (kind,)
    if limit is not None:
        sql += " LIMIT %s"
        params = (kind, limit)
    return [row[0] for row in connection.execute(sql, params).fetchall()]


def _db_get(connection, kind: str, record_id: str) -> dict | None:
    row = connection.execute("SELECT payload FROM signaldesk_documents WHERE kind = %s AND id = %s", (kind, record_id)).fetchone()
    return row[0] if row else None


def _db_put(connection, kind: str, record_id: str, payload: dict) -> None:
    connection.execute("""
        INSERT INTO signaldesk_documents (kind, id, payload)
        VALUES (%s, %s, %s::jsonb)
        ON CONFLICT (kind, id) DO UPDATE SET payload = EXCLUDED.payload, updated_at = now()
    """, (kind, record_id, json.dumps(payload, ensure_ascii=False)))


def _db_trim(connection, kind: str, keep: int) -> None:
    connection.execute("""
        DELETE FROM signaldesk_documents
        WHERE kind = %s AND id IN (
            SELECT id FROM signaldesk_documents WHERE kind = %s
            ORDER BY created_at DESC OFFSET %s
        )
    """, (kind, kind, keep))


def _local_path(kind: str) -> Path:
    return {"run": RUNS_PATH, "profile": PROFILES_PATH, "batch": BATCHES_PATH, "suppression": SUPPRESSIONS_PATH}[kind]


def _local_list(kind: str) -> list[dict]:
    path = _local_path(kind)
    try:
        value = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        return value if isinstance(value, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _local_write(kind: str, values: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = _local_path(kind)
    temp = path.with_suffix(".json.tmp")
    limit = {"run": 100, "profile": 50, "batch": 30, "suppression": None}[kind]
    temp.write_text(json.dumps(values if limit is None else values[:limit], ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def _read_unlocked() -> list[dict]:
    if not RUNS_PATH.exists():
        return []
    try:
        value = json.loads(RUNS_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def list_runs() -> list[dict]:
    if _using_postgres():
        with _connect_db() as connection:
            return _db_list(connection, "run", 100)
    with _lock:
        return _read_unlocked()


def save_run(run: dict) -> None:
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            _db_put(connection, "run", run["id"], run)
            _db_trim(connection, "run", 100)
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        runs = _read_unlocked()
        runs = [item for item in runs if item.get("id") != run.get("id")]
        runs.insert(0, run)
        temp = RUNS_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(runs[:100], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, RUNS_PATH)


def get_run(run_id: str) -> dict | None:
    if _using_postgres():
        with _connect_db() as connection:
            return _db_get(connection, "run", run_id)
    with _lock:
        return next((run for run in _read_unlocked() if run.get("id") == run_id), None)


def list_profiles() -> list[dict]:
    if _using_postgres():
        with _connect_db() as connection:
            return sorted(_db_list(connection, "profile", 50), key=lambda p: p.get("audienceName", "").casefold())
    with _lock:
        try:
            value = json.loads(PROFILES_PATH.read_text(encoding="utf-8")) if PROFILES_PATH.exists() else []
            return value if isinstance(value, list) else []
        except (OSError, json.JSONDecodeError):
            return []


def save_profile(profile: dict) -> dict:
    profile = dict(profile)
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            profiles = _db_list(connection, "profile")
            profile_id = profile.get("id") or "aud_" + __import__("hashlib").sha1(profile["audienceName"].casefold().encode()).hexdigest()[:12]
            profile["id"] = profile_id
            for current in profiles:
                if current.get("id") == profile_id or current.get("audienceName", "").casefold() == profile["audienceName"].casefold():
                    connection.execute("DELETE FROM signaldesk_documents WHERE kind = 'profile' AND id = %s", (current.get("id"),))
            _db_put(connection, "profile", profile_id, profile)
            _db_trim(connection, "profile", 50)
        return profile
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        profiles = list_profiles()
        profile_id = profile.get("id") or "aud_" + __import__("hashlib").sha1(profile["audienceName"].casefold().encode()).hexdigest()[:12]
        profile["id"] = profile_id
        profiles = [p for p in profiles if p.get("id") != profile_id and p.get("audienceName", "").casefold() != profile["audienceName"].casefold()]
        profiles.append(profile)
        profiles.sort(key=lambda p: p["audienceName"].casefold())
        temp = PROFILES_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(profiles[:50], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, PROFILES_PATH)
        return profile


def list_batches() -> list[dict]:
    if _using_postgres():
        with _connect_db() as connection:
            return _db_list(connection, "batch", 30)
    with _lock:
        try:
            value = json.loads(BATCHES_PATH.read_text(encoding="utf-8")) if BATCHES_PATH.exists() else []
            return value if isinstance(value, list) else []
        except (OSError, json.JSONDecodeError):
            return []


def get_batch(batch_id: str) -> dict | None:
    if _using_postgres():
        with _connect_db() as connection:
            return _db_get(connection, "batch", batch_id)
    with _lock:
        return next((batch for batch in list_batches() if batch.get("id") == batch_id), None)


def save_batch(batch: dict) -> dict:
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            _db_put(connection, "batch", batch["id"], batch)
            _db_trim(connection, "batch", 30)
        return batch
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        batches = list_batches()
        batches = [item for item in batches if item.get("id") != batch.get("id")]
        batches.insert(0, batch)
        temp = BATCHES_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(batches[:30], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, BATCHES_PATH)
        return batch


def create_batch_with_dedupe(batch: dict) -> dict:
    """Persist a new batch while excluding addresses already present in another batch."""
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            batches = _db_list(connection, "batch")
            seen = {record.get("contact", {}).get("email", "").casefold(): prior.get("campaignName", "")
                    for prior in batches for record in prior.get("records", [])
                    if record.get("contact", {}).get("email")}
            for record in batch.get("records", []):
                email = record.get("contact", {}).get("email", "").casefold()
                if email and email in seen and record.get("status") != "excluded":
                    record["status"] = "excluded"
                    record["reason"] = "Duplicate contact already exists in campaign: " + seen[email]
            _db_put(connection, "batch", batch["id"], batch)
            _db_trim(connection, "batch", 30)
        return batch
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        batches = list_batches()
        seen = {record.get("contact", {}).get("email", "").casefold(): prior.get("campaignName", "")
                for prior in batches for record in prior.get("records", [])
                if record.get("contact", {}).get("email")}
        for record in batch.get("records", []):
            email = record.get("contact", {}).get("email", "").casefold()
            if email and email in seen and record.get("status") != "excluded":
                record["status"] = "excluded"
                record["reason"] = "Duplicate contact already exists in campaign: " + seen[email]
        batches = [item for item in batches if item.get("id") != batch.get("id")]
        batches.insert(0, batch)
        temp = BATCHES_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(batches[:30], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, BATCHES_PATH)
        return batch


def mutate_batch(batch_id: str, update) -> dict | None:
    """Apply a batch mutation under the persistence lock to avoid stale overwrites."""
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            batch = _db_get(connection, "batch", batch_id)
            if batch is None:
                return None
            update(batch)
            _db_put(connection, "batch", batch_id, batch)
            return batch
    with _lock:
        batches = list_batches()
        batch = next((item for item in batches if item.get("id") == batch_id), None)
        if batch is None:
            return None
        update(batch)
        temp = BATCHES_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(batches[:30], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, BATCHES_PATH)
        return batch


def claim_batch_recipient_send(batch_id: str, record_id: str, idempotency_key: str, message_id: str, attempted_at: str) -> dict | None:
    """Atomically reserve a recipient across campaigns before calling SMTP."""
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            batch = _db_get(connection, "batch", batch_id)
            if batch is None:
                return None
            record = next((item for item in batch.get("records", []) if item.get("id") == record_id), None)
            if not record or batch.get("status") != "sending" or record.get("status") != "approved":
                return batch
            email = record.get("contact", {}).get("email", "").casefold()
            suppressed = {item.get("email", "").casefold() for item in _db_list(connection, "suppression")}
            duplicate = any(other_batch.get("id") != batch_id and other.get("contact", {}).get("email", "").casefold() == email
                            for other_batch in _db_list(connection, "batch") for other in other_batch.get("records", []))
            if email in suppressed or duplicate:
                record["status"] = "excluded"
                record["reason"] = "Address is on the global suppression list." if email in suppressed else "Duplicate contact already exists in another campaign."
            else:
                record["status"] = "sending"
                record["sendIdempotencyKey"] = idempotency_key
                record["messageId"] = message_id
                record["sendAttemptCount"] = record.get("sendAttemptCount", 0) + 1
                record["sendAttemptedAt"] = attempted_at
            batch["updatedAt"] = attempted_at
            _db_put(connection, "batch", batch_id, batch)
            return batch
    with _lock:
        batches = list_batches()
        batch = next((item for item in batches if item.get("id") == batch_id), None)
        if batch is None:
            return None
        record = next((item for item in batch.get("records", []) if item.get("id") == record_id), None)
        if not record or batch.get("status") != "sending" or record.get("status") != "approved":
            return batch
        email = record.get("contact", {}).get("email", "").casefold()
        suppressed = {item.get("email", "").casefold() for item in list_suppressions()}
        duplicate = any(other_batch.get("id") != batch_id and other.get("contact", {}).get("email", "").casefold() == email
                        for other_batch in batches for other in other_batch.get("records", []))
        if email in suppressed or duplicate:
            record["status"] = "excluded"
            record["reason"] = "Address is on the global suppression list." if email in suppressed else "Duplicate contact already exists in another campaign."
        else:
            record["status"] = "sending"
            record["sendIdempotencyKey"] = idempotency_key
            record["messageId"] = message_id
            record["sendAttemptCount"] = record.get("sendAttemptCount", 0) + 1
            record["sendAttemptedAt"] = attempted_at
        batch["updatedAt"] = attempted_at
        temp = BATCHES_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(batches[:30], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, BATCHES_PATH)
        return batch


def list_suppressions() -> list[dict]:
    if _using_postgres():
        with _connect_db() as connection:
            return sorted(_db_list(connection, "suppression"), key=lambda item: item.get("email", "").casefold())
    with _lock:
        try:
            value = json.loads(SUPPRESSIONS_PATH.read_text(encoding="utf-8")) if SUPPRESSIONS_PATH.exists() else []
            return value if isinstance(value, list) else []
        except (OSError, json.JSONDecodeError):
            return []


def add_suppressions(entries: list[dict]) -> list[dict]:
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            existing = {item.get("email", "").casefold(): item for item in _db_list(connection, "suppression")}
            for entry in entries:
                existing[entry["email"].casefold()] = entry
            values = sorted(existing.values(), key=lambda item: item.get("email", "").casefold())
            for item in values:
                _db_put(connection, "suppression", item["email"].casefold(), item)
        return values
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        existing = {item.get("email", "").casefold(): item for item in list_suppressions()}
        for entry in entries:
            email = entry["email"].casefold()
            existing[email] = entry
        values = sorted(existing.values(), key=lambda item: item.get("email", "").casefold())
        temp = SUPPRESSIONS_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, SUPPRESSIONS_PATH)
        return values


def remove_suppression(email: str) -> list[dict]:
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            connection.execute("DELETE FROM signaldesk_documents WHERE kind = 'suppression' AND id = %s", (email.casefold(),))
            return sorted(_db_list(connection, "suppression"), key=lambda item: item.get("email", "").casefold())
    with _lock:
        values = [item for item in list_suppressions() if item.get("email", "").casefold() != email.casefold()]
        temp = SUPPRESSIONS_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, SUPPRESSIONS_PATH)
        return values


def recover_interrupted_batches() -> None:
    """Make in-flight SMTP outcomes explicit after a process restart."""
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            batches = _db_list(connection, "batch", 30)
            for batch in batches:
                if batch.get("status") != "sending" and not any(r.get("status") == "sending" for r in batch.get("records", [])):
                    continue
                if batch.get("status") == "sending":
                    batch["status"] = "paused"
                for record in batch.get("records", []):
                    if record.get("status") == "sending":
                        record["status"] = "delivery_unknown"
                        record["sendError"] = "Process stopped during SMTP delivery; verify mailbox/provider before retrying."
                batch["updatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                _db_put(connection, "batch", batch["id"], batch)
        return
    with _lock:
        batches = list_batches()
        changed = False
        for batch in batches:
            if batch.get("status") != "sending" and not any(r.get("status") == "sending" for r in batch.get("records", [])):
                continue
            if batch.get("status") == "sending":
                batch["status"] = "paused"
            for record in batch.get("records", []):
                if record.get("status") == "sending":
                    record["status"] = "delivery_unknown"
                    record["sendError"] = "Process stopped during SMTP delivery; verify mailbox/provider before retrying."
            batch["updatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            changed = True
        if changed:
            temp = BATCHES_PATH.with_suffix(".json.tmp")
            temp.write_text(json.dumps(batches[:30], ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, BATCHES_PATH)


def update_review(run_id: str, action: str, subject: str, body: str, reason: str, duration_seconds: int, feedback: dict | None = None, reviewer_email: str | None = None) -> dict | None:
    if _using_postgres():
        with _connect_db() as connection:
            _db_lock(connection)
            run = _db_get(connection, "run", run_id)
            if run is None:
                return None
            if subject or body:
                run.setdefault("draft", {})
                if subject:
                    run["draft"]["subject"] = subject
                if body:
                    run["draft"]["body"] = body
            original_body = run.get("originalDraft", {}).get("body", "")
            edited_characters = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in SequenceMatcher(None, original_body, body).get_opcodes() if tag != "equal") if body else 0
            event = {"action": action, "reason": reason, "reviewedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "reviewerEmail": reviewer_email, "durationSeconds": max(0, min(duration_seconds, 86400)), "editedCharacters": edited_characters, "styleFeedback": feedback or {}}
            run.setdefault("reviewEvents", []).append(event)
            run["review"] = event
            run["status"] = {"approve": "Approved for use · not sent", "reject": "Rejected", "edit": "Edited · pending approval"}[action]
            _db_put(connection, "run", run_id, run)
            return run
    with _lock:
        runs = _read_unlocked()
        run = next((item for item in runs if item.get("id") == run_id), None)
        if run is None:
            return None
        if subject or body:
            run.setdefault("draft", {})
            if subject:
                run["draft"]["subject"] = subject
            if body:
                run["draft"]["body"] = body
        from datetime import datetime, timezone
        original_body = run.get("originalDraft", {}).get("body", "")
        edited_characters = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in SequenceMatcher(None, original_body, body).get_opcodes() if tag != "equal") if body else 0
        event = {"action": action, "reason": reason, "reviewedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "reviewerEmail": reviewer_email, "durationSeconds": max(0, min(duration_seconds, 86400)), "editedCharacters": edited_characters, "styleFeedback": feedback or {}}
        run.setdefault("reviewEvents", []).append(event)
        run["review"] = event
        run["status"] = {"approve": "Approved for use · not sent", "reject": "Rejected", "edit": "Edited · pending approval"}[action]
        temp = RUNS_PATH.with_suffix(".json.tmp")
        temp.write_text(json.dumps(runs[:100], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, RUNS_PATH)
        return run


def feedback_summary() -> dict:
    runs = list_runs()
    events = [event for run in runs for event in run.get("reviewEvents", ([run["review"]] if run.get("review") else []))]
    rejected = [event for event in events if event["action"] == "reject"]
    reasons: dict[str, int] = {}
    for run in rejected:
        reason = run.get("reason") or "Unspecified"
        reasons[reason] = reasons.get(reason, 0) + 1
    tone_ratings = [e["styleFeedback"]["toneFit"] for e in events if e.get("styleFeedback", {}).get("toneFit")]
    brand_ratings = [e["styleFeedback"]["brandFit"] for e in events if e.get("styleFeedback", {}).get("brandFit")]
    return {"totalRuns": len(runs), "reviewed": len(events), "approved": sum(e["action"] == "approve" for e in events), "edited": sum(e["action"] == "edit" for e in events), "rejected": len(rejected), "averageReviewSeconds": round(sum(e.get("durationSeconds", 0) for e in events) / max(1, len(events))), "averageToneFit": round(sum(tone_ratings) / max(1, len(tone_ratings)), 2) if tone_ratings else None, "averageBrandFit": round(sum(brand_ratings) / max(1, len(brand_ratings)), 2) if brand_ratings else None, "rejectionReasons": reasons}
