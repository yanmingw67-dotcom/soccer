"""PostgreSQL queue with per-item leases, fencing and durable state transitions."""

from collections.abc import Iterable
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator
from sqlalchemy import Connection, Engine, text

from backend.app.db.history import one, rows
from backend.app.ingest.contracts import Contract, InputError, Key, json_hash
from backend.app.p3.config import P3Settings

TERMINAL = {"SUCCEEDED", "PARTIAL", "FAILED", "BLOCKED", "CANCELLED", "EXPIRED"}
ACTIVE = ("QUEUED", "RUNNING", "READY", "AGENT", "ANALYZED")


class JobRequest(Contract):
    kind: Literal["MATCH_RESEARCH", "BATCH_RESEARCH", "SOURCE_REFRESH"]
    match_ids: tuple[UUID, ...] = Field(default=(), max_length=200)
    ai: bool = True
    source: Key | None = None

    @model_validator(mode="after")
    def validate_targets(self) -> "JobRequest":
        size = len(self.match_ids)
        if size != len(set(self.match_ids)) or (
            self.kind == "MATCH_RESEARCH" and size != 1
            or self.kind == "BATCH_RESEARCH" and not size
            or self.kind == "SOURCE_REFRESH" and size
            or self.kind != "SOURCE_REFRESH" and self.source is not None
        ):
            raise ValueError("invalid match list")
        return self


class JobSubmission(JobRequest):
    idempotency_key: Key


def event(
    conn: Connection, item: UUID, attempt: int, state: str, error: str | None = None,
) -> None:
    conn.execute(text("""
        INSERT INTO fra.p3_job_events(item_id,attempt,state,error_code)
        VALUES (:id,:attempt,:state,:error)
    """), dict(id=item, attempt=attempt, state=state, error=error))


def summarize(conn: Connection, job: UUID) -> None:
    # The advisory job lock orders competing finalizers for different items.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(CAST(:job AS text), 703))"),
                 {"job": job})
    found = rows(conn, "SELECT state FROM fra.p3_items WHERE job_id=:job", job=job)
    states = {entry["state"] for entry in found}
    if states == {"QUEUED"}:
        state = "QUEUED"
    elif states.intersection(ACTIVE):
        state = "RUNNING"
    elif len(states) == 1:
        state = states.pop()
    elif states.intersection({"SUCCEEDED", "PARTIAL"}):
        state = "PARTIAL"
    else:
        state = "FAILED"
    conn.execute(text("UPDATE fra.p3_jobs SET state=:state WHERE id=:job"),
                 dict(state=state, job=job))


def create_job(engine: Engine, config: P3Settings, request: JobSubmission) -> UUID:
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(801107)"))
        checksum = json_hash(request.model_dump(mode="json", exclude={"idempotency_key"}))
        old = one(conn, """
            SELECT id,request_hash FROM fra.p3_jobs WHERE namespace=:ns AND idem_key=:key
        """, ns=config.namespace, key=request.idempotency_key)
        if old:
            if old["request_hash"] != checksum:
                raise InputError("P3_IDEMPOTENCY_CONFLICT")
            return UUID(str(old["id"]))
        active = conn.execute(text("""
            SELECT count(*) FROM fra.p3_items WHERE state=ANY(:active)
        """), {"active": list(ACTIVE)}).scalar_one()
        targets: Iterable[UUID | None] = request.match_ids or (None,)
        if active + max(1, len(request.match_ids)) > config.queue_limit:
            raise InputError("P3_QUEUE_FULL")
        job = uuid4()
        commit = one(conn, """
            INSERT INTO fra.p3_jobs(id,namespace,idem_key,request_hash,kind,state,ai,source)
            VALUES (:id,:ns,:key,:sha,:kind,'QUEUED',:ai,:source) RETURNING created_at
        """, id=job, ns=config.namespace, key=request.idempotency_key,
            sha=checksum, kind=request.kind, ai=request.ai, source=request.source)
        assert commit is not None
        for match in targets:
            item = uuid4()
            conn.execute(text("""
                INSERT INTO fra.p3_items(id,job_id,match_id,state,cutoff)
                VALUES (:id,:job,:match,'QUEUED',:cutoff)
            """), dict(id=item, job=job, match=match, cutoff=commit["created_at"]))
            event(conn, item, 0, "QUEUED")
        return job


def detail(engine: Engine, config: P3Settings, job: UUID) -> dict[str, Any]:
    with engine.connect() as conn:
        item = one(conn, """
            SELECT id,namespace,kind,state,ai,created_at FROM fra.p3_jobs
            WHERE id=:id AND namespace=:ns
        """, id=job, ns=config.namespace)
        if item is None:
            raise InputError("P3_JOB_UNKNOWN")
        targets = rows(conn, """
            SELECT id,match_id,state,cutoff,kickoff,deadline,attempt,error_code,updated_at
            FROM fra.p3_items WHERE job_id=:id ORDER BY id
        """, id=job)
        changes = rows(conn, """
            SELECT e.item_id,e.state,e.attempt,e.error_code,e.at FROM fra.p3_job_events e
            JOIN fra.p3_items i ON i.id=e.item_id WHERE i.job_id=:id
            ORDER BY e.id DESC LIMIT 500
        """, id=job)
        return {**item, "items": [dict(row) for row in targets],
                "events": [dict(row) for row in changes]}


def change_job(engine: Engine, config: P3Settings, job: UUID, retry: bool) -> None:
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(801107)"))
        found = one(conn, """
            SELECT id FROM fra.p3_jobs WHERE id=:job AND namespace=:ns
        """, job=job, ns=config.namespace)
        if not found:
            raise InputError("P3_JOB_UNKNOWN")
        if retry:
            n = conn.execute(text("""
                SELECT count(*) FROM fra.p3_items WHERE state=ANY(:active)
            """), {"active": list(ACTIVE)}).scalar_one()
            retry_n = conn.execute(text("""
                SELECT count(*) FROM fra.p3_items WHERE job_id=:job
                  AND state IN ('FAILED','BLOCKED') AND attempt < 3
                  AND (deadline IS NULL OR deadline > clock_timestamp())
            """), {"job": job}).scalar_one()
            if n + retry_n > config.queue_limit:
                raise InputError("P3_QUEUE_FULL")
        found_rows = rows(conn, """
            UPDATE fra.p3_items SET state=:next,lease_until=NULL,updated_at=clock_timestamp(),
                error_code=NULL
            WHERE job_id=:job AND (
                (:retry AND state IN ('FAILED','BLOCKED') AND attempt < 3
                    AND (deadline IS NULL OR deadline > clock_timestamp()))
                OR (NOT :retry AND state IN ('QUEUED','READY','ANALYZED'))
            ) RETURNING id,attempt,state
        """, next="QUEUED" if retry else "CANCELLED", job=job, retry=retry)
        if not found_rows:
            raise InputError("P3_JOB_TRANSITION_DENIED")
        for row in found_rows:
            event(conn, row["id"], row["attempt"], row["state"])
        summarize(conn, job)


def claim(engine: Engine, config: P3Settings, *, agent: bool) -> dict[str, Any] | None:
    with engine.begin() as conn:
        settle = "'READY','AGENT'" if agent else "'QUEUED','RUNNING','ANALYZED'"
        extra = "" if agent else (",i.match_id,i.cutoff,i.snapshot_id,i.kickoff,i.statistics,"
                                  "j.idem_key,j.source")
        keys = list(config.research_batch.jobs.values()) if agent and config.research_batch else []
        result = one(conn, f"""
            WITH candidate AS (
                SELECT i.id,i.state AS previous
                FROM fra.p3_items i JOIN fra.p3_jobs j ON j.id=i.job_id
                WHERE j.namespace=:ns AND i.state IN ({settle})
                  AND (NOT :batch_scope OR j.idem_key=ANY(:batch_keys))
                  AND (i.state NOT IN ('AGENT','RUNNING') OR i.lease_until < clock_timestamp())
                ORDER BY i.updated_at,i.id FOR UPDATE OF i SKIP LOCKED LIMIT 1
            )
            UPDATE fra.p3_items i SET state=:next,
                attempt=i.attempt + CASE WHEN c.previous='ANALYZED' THEN 0 ELSE 1 END,
                lease_until=clock_timestamp() + (:lease * interval '1 second'),
                updated_at=clock_timestamp()
            FROM candidate c,fra.p3_jobs j WHERE i.id=c.id AND j.id=i.job_id
            RETURNING i.id,i.job_id,i.attempt,i.deadline,c.previous,j.kind,j.ai
            {extra}
        """, next="AGENT" if agent else "RUNNING", ns=config.namespace,
            lease=config.lease_seconds, batch_scope=bool(keys), batch_keys=keys)
        if not result:
            return None
        event(conn, result["id"], result["attempt"], "AGENT" if agent else "RUNNING")
        if not agent:
            summarize(conn, result["job_id"])
        return dict(result)


def fenced(conn: Connection, item: dict[str, Any], old: str) -> bool:
    return one(conn, """
        SELECT id FROM fra.p3_items
        WHERE id=:id AND attempt=:attempt AND state=:state AND lease_until>clock_timestamp()
        FOR UPDATE
    """, id=item["id"], attempt=item["attempt"], state=old) is not None


def transition(
    conn: Connection, item: dict[str, Any], state: str, *, agent: bool = False,
    error: str | None = None,
) -> None:
    conn.execute(text("""
        UPDATE fra.p3_items SET state=:state,error_code=:error,lease_until=NULL,
        updated_at=clock_timestamp() WHERE id=:id
    """), dict(id=item["id"], state=state, error=error))
    event(conn, item["id"], item["attempt"], state, error)
    if not agent:
        summarize(conn, item["job_id"])
