import logging
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import SQLAlchemyError

from backend.app.db.history import insert, one, rows
from backend.app.ingest.contracts import (
    POLICY_VERSION,
    InputError,
    Manifest,
    Namespace,
    Source,
    Status,
    check_uri,
    conservative_bound,
    date_cutoff,
    digest,
    json_hash,
    json_text,
    normalized,
    utc,
)
from backend.app.ingest.csv_adapter import CsvAdapter, Fixture, ProviderAdapter, Record
from backend.app.ingest.quality import summarize
from backend.app.ingest.review_scope import require_p2_admission
from backend.app.ingest.storage import RawStore

logger = logging.getLogger(__name__)
ADAPTERS: dict[str, ProviderAdapter] = dict.fromkeys(
    ("football-data", "openfootball-csv", "mapped-csv"), CsvAdapter()
)
COUNTS = (
    "source_rows",
    "raw_rows",
    "parsed",
    "rejected",
    "duplicate",
    "created",
    "existing",
    "revised",
)


def required_id(value: UUID | None) -> UUID:
    if value is None:
        raise RuntimeError("expected inserted identifier")
    return value


def source_row(conn: Connection, namespace: Namespace, source_key: str) -> RowMapping:
    found = one(
        conn,
        "SELECT * FROM fra.data_sources WHERE namespace=:ns AND source_key=:key",
        ns=namespace,
        key=source_key,
    )
    if found is None:
        raise InputError("UNKNOWN_SOURCE")
    return found


def register_source(engine: Engine, source: Source) -> UUID:
    values = source.model_dump()
    with engine.begin() as conn:
        inserted = insert(conn, "data_sources", values, ignore_conflict=True)
        if inserted:
            return inserted
        found = source_row(conn, source.namespace, source.source_key)
        if any(found[key] != value for key, value in values.items()):
            raise InputError("SOURCE_REGISTRATION_CONFLICT")
        return UUID(str(found["id"]))


class ImportBatch:
    def __init__(
        self,
        conn: Connection,
        manifest: Manifest,
        batch_id: UUID,
        source_id: UUID,
        observed_at: datetime,
        verified_live: bool = False,
    ) -> None:
        self.verified_live = verified_live
        self.conn = conn
        self.manifest = manifest
        self.namespace = manifest.dataset_kind
        self.batch_id = batch_id
        self.source_id = source_id
        self.observed_at = observed_at
        self.adapter = ADAPTERS[manifest.adapter]
        self.competition_id, self.season_id = self.identities()

    def ensure(
        self,
        table: str,
        values: dict[str, Any],
        keys: tuple[str, ...],
    ) -> UUID:
        inserted = insert(self.conn, table, values, ignore_conflict=True)
        if inserted:
            return inserted
        where = " AND ".join(f"{key}=:{key}" for key in keys)
        record = one(
            self.conn,
            f"SELECT * FROM fra.{table} WHERE {where}",
            **{key: values[key] for key in keys},
        )
        if record is None or any(record[key] != value for key, value in values.items()):
            raise InputError("IDENTITY_METADATA_CONFLICT")
        return UUID(str(record["id"]))

    def identities(self) -> tuple[UUID, UUID]:
        m = self.manifest
        ns = self.namespace
        competition_id = self.ensure(
            "competitions",
            {
                "namespace": ns,
                "competition_key": m.competition_key,
                "country": m.country,
                "format": "LEAGUE",
            },
            ("namespace", "competition_key"),
        )
        season_id = self.ensure(
            "seasons",
            {
                "namespace": ns,
                "competition_id": competition_id,
                "season_key": m.season_key,
                "starts_on": m.starts_on,
                "ends_on": m.ends_on,
                "expected_matches": m.expected_matches,
            },
            ("namespace", "competition_id", "season_key"),
        )
        self.ensure(
            "source_seasons",
            {
                "namespace": ns,
                "source_id": self.source_id,
                "season_id": season_id,
                "provider_competition": m.provider_competition,
                "provider_season": m.provider_season,
            },
            ("namespace", "source_id", "provider_competition", "provider_season"),
        )
        for alias in m.aliases:
            if alias.valid_from > alias.valid_to:
                raise InputError("INVALID_ALIAS_DATES")
            team_id = self.ensure(
                "teams",
                {
                    "namespace": ns,
                    "team_key": alias.team_key,
                    "name": alias.name,
                },
                ("namespace", "team_key"),
            )
            insert(
                self.conn,
                "team_aliases",
                {
                    "namespace": ns,
                    "source_id": self.source_id,
                    "competition_id": competition_id,
                    "team_id": team_id,
                    "alias": alias.alias,
                    "normalized": normalized(alias.alias),
                    "valid_from": alias.valid_from,
                    "valid_to": alias.valid_to,
                    "reviewed_by": alias.reviewed_by,
                    "evidence": alias.evidence,
                    "recorded_at": self.observed_at,
                    "review_status": "APPROVED",
                },
                ignore_conflict=True,
            )
        return competition_id, season_id

    def team(self, alias: str, day: date) -> tuple[UUID, str]:
        found = rows(
            self.conn,
            """
            SELECT DISTINCT t.id,t.team_key FROM fra.team_aliases a
            JOIN fra.teams t ON (t.namespace,t.id)=(a.namespace,a.team_id)
            WHERE a.namespace=:ns AND a.source_id=:source AND a.competition_id=:competition
                  AND a.normalized=:alias AND :day BETWEEN a.valid_from AND a.valid_to
        """,
            ns=self.namespace,
            source=self.source_id,
            competition=self.competition_id,
            alias=normalized(alias),
            day=day,
        )
        if not found:
            raise InputError("UNMAPPED_ALIAS", "team")
        if len(found) != 1:
            raise InputError("AMBIGUOUS_ALIAS", "team")
        return UUID(str(found[0]["id"])), str(found[0]["team_key"])

    def identify(self, fixture: Fixture, home: UUID, away: UUID, raw_id: UUID) -> tuple[UUID, bool]:
        if home == away:
            raise InputError("SAME_TEAM", "home", "away")
        key_suffix = (
            fixture.provider_id if self.manifest.identity == "PROVIDER_ID" else f"{home}:{away}"
        )
        key = f"{self.season_id}:{key_suffix}"
        scope = {
            "ns": self.namespace,
            "source": self.source_id,
            "key": key,
            "season": self.season_id,
            "home": home,
            "away": away,
        }
        link = one(
            self.conn,
            """
            SELECT m.id,m.home_id,m.away_id FROM fra.match_source_links l
            JOIN fra.matches m ON (m.namespace,m.id)=(l.namespace,l.match_id)
            WHERE l.namespace=:ns AND l.source_id=:source AND l.source_match_key=:key
        """,
            **scope,
        )
        if link:
            if (link["home_id"], link["away_id"]) != (home, away):
                raise InputError("PROVIDER_IDENTITY_CONFLICT", "match_id", "teams")
            return UUID(str(link["id"])), False
        existing = one(
            self.conn,
            """
            SELECT id FROM fra.matches WHERE namespace=:ns AND season_id=:season
            AND home_id=:home AND away_id=:away
        """,
            **scope,
        )
        if existing:
            if not self.verified_live or fixture.status != Status.SCHEDULED or not fixture.kickoff:
                raise InputError("MATCH_IDENTITY_NOT_PROVEN", "match_id", "teams")
            existing_match = UUID(str(existing["id"]))
            latest = one(self.conn, """
                SELECT kickoff_utc,status FROM fra.match_revisions
                WHERE namespace=:ns AND match_id=:id ORDER BY revision DESC LIMIT 1
            """, ns=self.namespace, id=existing_match)
            already_linked = one(self.conn, """
                SELECT id FROM fra.match_source_links
                WHERE namespace=:ns AND source_id=:source AND match_id=:id
            """, ns=self.namespace, source=self.source_id, id=existing_match)
            if (not latest or latest["kickoff_utc"] != fixture.kickoff
                    or latest["status"] != Status.SCHEDULED or already_linked):
                raise InputError("MATCH_IDENTITY_NOT_PROVEN", "match_id", "teams")
            insert(self.conn, "match_source_links", {
                "namespace": self.namespace, "source_id": self.source_id,
                "match_id": existing_match, "source_match_key": key,
                "strategy": self.manifest.identity, "raw_id": raw_id,
            })
            return existing_match, False
        match_id = required_id(
            insert(
                self.conn,
                "matches",
                {
                    "namespace": self.namespace,
                    "competition_id": self.competition_id,
                    "season_id": self.season_id,
                    "home_id": home,
                    "away_id": away,
                },
            )
        )
        insert(
            self.conn,
            "match_source_links",
            {
                "namespace": self.namespace,
                "source_id": self.source_id,
                "match_id": match_id,
                "source_match_key": key,
                "strategy": self.manifest.identity,
                "raw_id": raw_id,
            },
        )
        return match_id, True

    def publication(
        self,
        when: datetime | None,
        evidence: str,
        revision_evidence: str,
    ) -> tuple[datetime | None, str, str | None]:
        if when is not None:
            if not evidence or when > self.observed_at:
                raise InputError("INVALID_AVAILABILITY_EVIDENCE", "available_at")
            if self.namespace == Namespace.REAL:
                try:
                    check_uri(evidence)
                except ValueError:
                    raise InputError("INVALID_AVAILABILITY_EVIDENCE", "available_at") from None
            return when, "PUBLISHED", evidence
        if revision_evidence:
            return self.observed_at, "FIRST_OBSERVED", revision_evidence
        return None, "UNKNOWN", None

    def revision(
        self,
        table: str,
        match_id: UUID,
        raw_id: UUID,
        content: dict[str, Any],
        availability: tuple[datetime | None, str, str | None],
        correction_proof: str,
        **extra: Any,
    ) -> bool:
        prior = one(
            self.conn,
            f"""
            SELECT * FROM fra.{table} WHERE namespace=:ns AND match_id=:match
            ORDER BY revision DESC LIMIT 1
        """,
            ns=self.namespace,
            match=match_id,
        )
        at, basis, evidence = availability
        if prior is not None:
            unchanged = all(prior[field] == value for field, value in content.items())
            improves_evidence = (
                prior["available_at"] is None and at is not None
                and (basis == "PUBLISHED" or self.verified_live and basis == "FIRST_OBSERVED")
            )
            if unchanged and not improves_evidence:
                return False
            if not unchanged and not correction_proof:
                raise InputError("UNVERIFIED_REVISION", "match_id", "revision")
            if basis == "CONSERVATIVE_ASSUMPTION":
                raise InputError("UNVERIFIED_REVISION", "available_at")
        insert(
            self.conn,
            table,
            {
                "namespace": self.namespace,
                "match_id": match_id,
                "raw_id": raw_id,
                "revision": int(prior["revision"]) + 1 if prior else 1,
                **content,
                "available_at": at,
                "observed_at": self.observed_at,
                "availability_basis": basis,
                "evidence": evidence,
                **extra,
            },
        )
        return True

    def apply(self, fixture: Fixture, raw_id: UUID, row_key: str) -> tuple[UUID, str]:
        home, home_key = self.team(fixture.home, fixture.day)
        away, away_key = self.team(fixture.away, fixture.day)
        match_id, created = self.identify(fixture, home, away, raw_id)
        m = self.manifest
        correction = fixture.revision_evidence
        result_correction = correction
        if correction and self.namespace == Namespace.REAL:
            try:
                check_uri(correction)
            except ValueError:
                raise InputError("UNVERIFIED_REVISION", "revision") from None
        shared = {
            "local_date": fixture.day,
            "source_timezone": m.source_timezone,
            "kickoff_utc": fixture.kickoff,
            "status": fixture.status,
        }
        schedule_at = self.publication(fixture.schedule_at, fixture.schedule_evidence, correction)
        schedule_content = {
            **shared,
            "time_precision": "MINUTE" if fixture.kickoff else "DATE",
            "event_at": fixture.kickoff,
            "venue": fixture.venue or None,
            "neutral": fixture.neutral,
        }
        boundary = fixture.kickoff or date_cutoff(fixture.day, m.source_timezone)
        if created and fixture.status == Status.FINISHED and schedule_at[0] is not None:
            if schedule_at[0] <= boundary and schedule_at[1] == "PUBLISHED":
                self.revision(
                    "match_revisions",
                    match_id,
                    raw_id,
                    {**schedule_content, "status": Status.SCHEDULED},
                    schedule_at,
                    "",
                )
                correction = correction or "regulated archive completion"
                schedule_at = (self.observed_at, "FIRST_OBSERVED", m.uri)
        schedule_changed = self.revision(
            "match_revisions",
            match_id,
            raw_id,
            schedule_content,
            schedule_at,
            correction,
        )
        result_changed = False
        terminal = fixture.status not in {Status.SCHEDULED, Status.POSTPONED}
        withdraw = (
            not terminal
            and not created
            and one(
                self.conn,
                """
                SELECT id FROM fra.match_results WHERE namespace=:ns AND match_id=:id
                ORDER BY revision DESC LIMIT 1
            """,
                ns=self.namespace,
                id=match_id,
            )
            is not None
        )
        if terminal or withdraw:
            at = self.publication(fixture.result_at, fixture.result_evidence, result_correction)
            if (
                at[0] is None
                and fixture.status == Status.FINISHED
                and created
                and not result_correction
                and m.conservative_approval
                and (home_key, away_key) not in m.conservative_exclusions
                and row_key in m.conservative_rows
            ):
                bound = conservative_bound(fixture.day, m.source_timezone)
                if bound <= self.observed_at:
                    at = bound, "CONSERVATIVE_ASSUMPTION", m.conservative_approval
            if (
                fixture.status == Status.FINISHED
                and at[0] is not None
                and (
                    fixture.result_event
                    and fixture.result_event > at[0]
                    or fixture.kickoff
                    and fixture.kickoff + timedelta(minutes=90) > at[0]
                )
            ):
                raise InputError("RESULT_TIME_CONFLICT", "result_event", "available_at")
            result_changed = self.revision(
                "match_results",
                match_id,
                raw_id,
                {
                    **shared,
                    "goals_home": fixture.goals_home,
                    "goals_away": fixture.goals_away,
                    "event_at": fixture.result_event,
                },
                at,
                result_correction,
                policy_version=POLICY_VERSION if at[1] == "CONSERVATIVE_ASSUMPTION" else None,
            )
        status = (
            "CREATED"
            if created
            else "REVISED"
            if schedule_changed or result_changed
            else "EXISTING"
        )
        return match_id, status

    def process(self, record: Record, counters: Counter[str], seen: dict[str, UUID | None]) -> None:
        ns = self.namespace
        row_hash = json_hash(record.cells)
        raw_id = required_id(
            insert(
                self.conn,
                "raw_records",
                {
                    "namespace": ns,
                    "batch_id": self.batch_id,
                    "line_number": record.line_number,
                    "line_hash": row_hash,
                    "cells": record.cells,
                },
                json_fields=("cells",),
            )
        )
        counters["raw_rows"] += 1
        match_id = None
        if row_hash in seen:
            disposition = "DUPLICATE"
            match_id = seen[row_hash]
        else:
            try:
                fixture = self.adapter.fixture(record, self.manifest)
                counters["parsed"] += 1
                with self.conn.begin_nested():
                    match_id, disposition = self.apply(fixture, raw_id, row_hash)
                if max(fixture.goals_home or 0, fixture.goals_away or 0) > 12:
                    self.issue(raw_id, "EXTREME_SCORE", ("goals",), "WARNING", match_id)
            except InputError as exc:
                disposition = "QUARANTINED"
                self.issue(raw_id, exc.code, exc.fields, "ERROR", match_id)
            seen[row_hash] = match_id
        counters["rejected" if disposition == "QUARANTINED" else disposition.lower()] += 1
        insert(
            self.conn,
            "row_outcomes",
            {
                "namespace": ns,
                "raw_id": raw_id,
                "match_id": match_id,
                "disposition": disposition,
            },
        )

    def issue(
        self,
        raw_id: UUID,
        code: str,
        fields: tuple[str, ...],
        severity: str,
        match_id: UUID | None,
    ) -> None:
        insert(
            self.conn,
            "data_issues",
            {
                "namespace": self.namespace,
                "batch_id": self.batch_id,
                "raw_id": raw_id,
                "match_id": match_id,
                "code": code,
                "severity": severity,
                "fields": fields,
                "review_status": "OPEN",
            },
            json_fields=("fields",),
        )


def import_csv(
    engine: Engine,
    store: RawStore,
    manifest: Manifest,
    content: bytes,
    observed_at: datetime,
    *,
    fetched_at: datetime | None = None,
    upstream: bytes | None = None,
    verified_live: bool = False,
) -> dict[str, Any]:
    ns = manifest.dataset_kind
    require_p2_admission(manifest)
    observed_at = utc(observed_at)
    fetched_at = utc(fetched_at) if fetched_at else None
    if observed_at > datetime.now(UTC) or fetched_at and fetched_at > observed_at:
        raise InputError("INVALID_OBSERVATION_TIME")
    sha = digest(content)
    if manifest.csv_sha256 and sha != manifest.csv_sha256:
        raise InputError("CSV_HASH_MISMATCH")
    if (digest(upstream) if upstream else None) != manifest.upstream_sha256:
        raise InputError("UPSTREAM_HASH_MISMATCH")
    manifest_dict = manifest.model_dump(mode="json")
    manifest_hash = json_hash(manifest_dict)
    idem = json_hash([ns, manifest.source_key, sha, manifest.parser_version, manifest_hash])
    failure: InputError | None = None
    report: dict[str, Any] = {}
    with engine.begin() as conn:
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:scope))"), {"scope": f"fra-p1-{ns}"}
        )
        source = source_row(conn, ns, manifest.source_key)
        if (
            not source["enabled"]
            or ns == Namespace.REAL
            and (
                source["terms_status"] != "APPROVED"
                or manifest.authorization_ref != source["terms_ref"]
                or source["verified_at"] > observed_at
            )
        ):
            raise InputError("SOURCE_NOT_AUTHORIZED")
        store.put(content)
        if upstream is not None:
            store.put(upstream)
        artifact = insert(
            conn,
            "raw_artifacts",
            {
                "namespace": ns,
                "source_id": source["id"],
                "uri": manifest.uri,
                "filename": manifest.filename,
                "sha256": sha,
                "byte_size": len(content),
                "storage_key": sha,
                "observed_at": observed_at,
                "fetched_at": fetched_at,
                "metadata": {
                    "upstream_sha256": manifest.upstream_sha256,
                    "upstream_uri": manifest.upstream_uri,
                },
            },
            json_fields=("metadata",),
            ignore_conflict=True,
        )
        prior = one(
            conn,
            """
            SELECT b.id,b.state,a.observed_at FROM fra.import_batches b
            JOIN fra.raw_artifacts a ON (a.namespace,a.id)=(b.namespace,b.artifact_id)
            WHERE b.namespace=:ns AND b.idem_key=:idem
        """,
            ns=ns,
            idem=idem,
        )
        if prior and prior["state"] in {"SUCCEEDED", "PARTIAL"}:
            q = one(
                conn,
                """
                SELECT report FROM fra.quality_reports WHERE namespace=:ns AND batch_id=:batch
            """,
                ns=ns,
                batch=prior["id"],
            )
            if q is None:
                raise RuntimeError("batch report missing")
            insert(
                conn,
                "import_attempts",
                {
                    "namespace": ns,
                    "batch_id": prior["id"],
                    "state": "REUSED",
                    "attempted_at": datetime.now(UTC),
                },
            )
            return {**q["report"], "reused": True}

        counters: Counter[str] = Counter(dict.fromkeys(COUNTS, 0))
        if prior:
            batch = UUID(str(prior["id"]))
            conn.execute(
                text("""
                UPDATE fra.import_batches SET state='RUNNING',finished_at=NULL,counts='{}',
                    error_code=NULL WHERE namespace=:ns AND id=:batch
            """),
                {"ns": ns, "batch": batch},
            )
        else:
            if artifact is None:
                artifact_row = one(
                    conn,
                    """
                    SELECT id FROM fra.raw_artifacts WHERE namespace=:ns AND source_id=:source
                    AND uri=:uri AND sha256=:sha AND observed_at=:seen
                """,
                    ns=ns,
                    source=source["id"],
                    uri=manifest.uri,
                    sha=sha,
                    seen=observed_at,
                )
                assert artifact_row is not None
                artifact = UUID(str(artifact_row["id"]))
            batch = required_id(
                insert(
                    conn,
                    "import_batches",
                    {
                        "namespace": ns,
                        "artifact_id": artifact,
                        "adapter": manifest.adapter,
                        "parser_version": manifest.parser_version,
                        "manifest_hash": manifest_hash,
                        "manifest": manifest_dict,
                        "idem_key": idem,
                        "state": "RUNNING",
                        "started_at": datetime.now(UTC),
                        "counts": {},
                    },
                    json_fields=("manifest", "counts"),
                )
            )
        try:
            with conn.begin_nested():
                run = ImportBatch(
                    conn,
                    manifest,
                    batch,
                    source["id"],
                    prior["observed_at"] if prior else observed_at,
                    verified_live,
                )
                records = list(run.adapter.records(content, manifest))
                if not records:
                    raise InputError("CSV_EMPTY")
                counters["source_rows"] = len(records)
                seen: dict[str, UUID | None] = {}
                for record in records:
                    run.process(record, counters, seen)
                store.get(sha)
                if manifest.upstream_sha256:
                    store.get(manifest.upstream_sha256)
                report = summarize(conn, manifest, run.season_id, batch, sha, counters)
                insert(
                    conn,
                    "quality_reports",
                    {
                        "namespace": ns,
                        "batch_id": batch,
                        "generated_at": datetime.now(UTC),
                        "snapshot_sha": report["snapshot_sha256"],
                        "report": report,
                        "version": 1,
                    },
                    json_fields=("report",),
                )
        except (InputError, SQLAlchemyError, OSError) as exc:
            failure = exc if isinstance(exc, InputError) else InputError("IMPORT_IO_OR_DATABASE")
        state = "FAILED" if failure else "PARTIAL" if counters["rejected"] else "SUCCEEDED"
        counts = {"source_rows": counters["source_rows"]} if failure else dict(counters)
        conn.execute(
            text("""
            UPDATE fra.import_batches SET state=:state,finished_at=:finished,
                counts=CAST(:counts AS jsonb),error_code=:code WHERE namespace=:ns AND id=:batch
        """),
            {
                "state": state,
                "finished": datetime.now(UTC),
                "counts": json_text(counts),
                "code": failure.code if failure else None,
                "ns": ns,
                "batch": batch,
            },
        )
        insert(
            conn,
            "import_attempts",
            {
                "namespace": ns,
                "batch_id": batch,
                "state": state,
                "attempted_at": datetime.now(UTC),
                "error_code": failure.code if failure else None,
            },
        )
    logger.info(
        "import_finished",
        extra={
            "batch_id": str(batch),
            "source_key": manifest.source_key,
            "counts": counts,
            "error_code": failure.code if failure else None,
        },
    )
    if failure:
        raise failure
    return {**report, "reused": False}
