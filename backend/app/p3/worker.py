"""Trusted admission and publication, with an independent least-privilege Agent worker."""

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from sqlalchemy import Connection, Engine, text

from backend.app.db.history import one, rows
from backend.app.features.pit import PitQuery
from backend.app.features.training import PublicationCatalog, TrainingSnapshot, freeze_training
from backend.app.ingest.contracts import InputError, Namespace, json_hash, json_text
from backend.app.modeling.baselines import FAMILIES
from backend.app.p3.agent import (
    LEGACY_DEEPSEEK_PROMPT_VERSION,
    LEGACY_PROMPT_VERSION,
    AttemptBudget,
    Diagnostic,
    NodeResult,
    ResearchAgent,
    provider,
)
from backend.app.p3.analysis import NODES, ClaimRejected, resolve, verify
from backend.app.p3.config import P3Settings
from backend.app.p3.evidence import AgentInput, Evidence, Node, historical_form
from backend.app.p3.feeds import LOTTERY_FRESH, Feed, FeedRunner
from backend.app.p3.jobs import claim, event, fenced, transition
from backend.app.p3.predictor import PredictionRequest
from backend.app.p3.read import LINK, LOTTERY_CURRENT
from backend.app.p3.sources import FactorObservation
from backend.app.registry.research import address, read, write_training_snapshot

ModelRunner = Callable[[PredictionRequest], dict[str, dict[str, Any]]]


def model_rpc(config: P3Settings, request: PredictionRequest) -> dict[str, dict[str, Any]]:
    try:
        with httpx.Client(timeout=50, follow_redirects=False, trust_env=False) as client:
            response = client.post(config.predictor_url, content=request.model_dump_json(),
                                   headers={"Content-Type": "application/json"})
            response.raise_for_status()
            return dict(response.json())
    except (httpx.HTTPError, ValueError):
        raise InputError("P3_PREDICTOR_UNAVAILABLE") from None


def schedule(
    conn: Connection, operational: Connection, ns: Namespace, match: UUID, *,
    for_llm: bool = False,
) -> dict[str, Any]:
    found = one(conn, """
        SELECT m.id,m.home_id,m.away_id,h.name AS home,a.name AS away,
               c.competition_key,r.status,r.kickoff_utc,r.source_key
        FROM fra.matches m
        JOIN fra.competitions c ON (c.namespace,c.id)=(m.namespace,m.competition_id)
        JOIN fra.teams h ON (h.namespace,h.id)=(m.namespace,m.home_id)
        JOIN fra.teams a ON (a.namespace,a.id)=(m.namespace,m.away_id)
        JOIN LATERAL (
          SELECT v.status,v.kickoff_utc,s.source_key
          FROM fra.match_revisions v
          JOIN fra.raw_records raw ON (raw.namespace,raw.id)=(v.namespace,v.raw_id)
          JOIN fra.import_batches b ON (b.namespace,b.id)=(raw.namespace,raw.batch_id)
          JOIN fra.raw_artifacts a ON (a.namespace,a.id)=(b.namespace,b.artifact_id)
          JOIN fra.data_sources s ON (s.namespace,s.id)=(a.namespace,a.source_id)
          WHERE v.namespace=m.namespace AND v.match_id=m.id ORDER BY v.revision DESC LIMIT 1
        ) r ON true
        WHERE m.namespace=:ns AND m.id=:match
    """, ns=ns, match=match)
    if not found or found["status"] != "SCHEDULED" or not found["kickoff_utc"]:
        raise InputError("P3_SCHEDULE_UNAVAILABLE")
    associations = rows(conn, """
        SELECT s.source_key FROM fra.match_source_links l
        JOIN fra.data_sources s ON (s.namespace,s.id)=(l.namespace,l.source_id)
        WHERE l.namespace=:ns AND l.match_id=:match
    """, ns=ns, match=match)
    feeds = rows(operational, """
        SELECT s.source,s.enabled,s.last_error,s.llm_allowed, EXISTS(
            SELECT 1 FROM fra.p3_source_attempts a
            WHERE (a.namespace,a.source)=(s.namespace,s.source) AND a.native_provider IS NOT NULL
        ) AS native, EXISTS(
            SELECT 1 FROM fra.p3_source_receipts r
            WHERE (r.namespace,r.source)=(s.namespace,s.source)
              AND COALESCE(r.source_as_of,r.observed_at) >
                clock_timestamp() - s.freshness_seconds * interval '1 second'
              AND jsonb_exists(r.event_keys,CAST(:match AS text))
              AND NOT EXISTS (
                SELECT 1 FROM fra.p3_source_receipts f
                WHERE (f.namespace,f.source)=(r.namespace,r.source)
                  AND f.mode='FULL' AND f.id>r.id
              )
        ) AS current
        FROM fra.p3_sources s
        WHERE s.namespace=:ns AND s.source=ANY(:sources) AND s.kind='FIXTURE'
    """, ns=ns, sources=[entry["source_key"] for entry in associations], match=match)
    if feeds and not any(feed["enabled"] and not feed["last_error"] and feed["current"]
                         for feed in feeds):
        raise InputError("P3_FIXTURE_SOURCE_STALE")
    for feed in feeds:
        if feed["source"] == found["source_key"] and feed["native"]:
            if not feed["enabled"] or feed["last_error"] or not feed["current"]:
                raise InputError("P3_FIXTURE_SOURCE_STALE")
            if for_llm and not feed["llm_allowed"]:
                raise InputError("P3_FIXTURE_EGRESS_NOT_AUTHORIZED")
    revisions = rows(operational, """
        SELECT DISTINCT ON (o.source,o.external_key) o.kind,o.match_id,o.body
        FROM fra.p3_observations o JOIN fra.p3_sources s USING(namespace,source)
        WHERE o.namespace=:ns AND o.match_id=:match AND o.kind IN ('FIXTURE','RESULT')
          AND s.enabled
        ORDER BY o.source,o.external_key,o.observed_at DESC,o.id DESC
    """, ns=ns, match=match)
    for latest in revisions:
        if (
            latest["kind"] == "RESULT" or latest["body"]["status"] != "SCHEDULED"
            or latest["body"]["kickoff"] is None
            or datetime.fromisoformat(latest["body"]["kickoff"]) != found["kickoff_utc"]
        ):
            raise InputError("P3_SCHEDULE_CHANGED")
    return dict(found)


def check_training_egress(
    history: Connection, operational: Connection, ns: Namespace, versions: list[UUID],
) -> None:
    if not versions:
        return
    blocked = rows(operational, """
        SELECT s.source FROM fra.p3_sources s WHERE s.namespace=:ns
          AND (NOT s.enabled OR NOT s.llm_allowed)
          AND EXISTS(SELECT 1 FROM fra.p3_source_attempts a
                     WHERE (a.namespace,a.source)=(s.namespace,s.source)
                       AND a.native_provider IS NOT NULL)
    """, ns=ns)
    if blocked and one(history, """
        SELECT 1 FROM fra.match_results r
        JOIN fra.raw_records raw ON (raw.namespace,raw.id)=(r.namespace,r.raw_id)
        JOIN fra.import_batches b ON (b.namespace,b.id)=(raw.namespace,raw.batch_id)
        JOIN fra.raw_artifacts a ON (a.namespace,a.id)=(b.namespace,b.artifact_id)
        JOIN fra.data_sources s ON (s.namespace,s.id)=(a.namespace,a.source_id)
        WHERE r.namespace=:ns AND r.id=ANY(:versions) AND s.source_key=ANY(:sources)
        LIMIT 1
    """, ns=ns, versions=versions, sources=[row["source"] for row in blocked]):
        # FORM and model projections can both derive from native results.
        raise InputError("P3_FIXTURE_EGRESS_NOT_AUTHORIZED")


def collect_factors(
    conn: Connection, snapshot: TrainingSnapshot, *, for_llm: bool,
) -> list[Evidence]:
    target = snapshot.envelope.features.target
    selected = rows(conn, f"""
        SELECT o.* FROM (
          SELECT DISTINCT ON (o.source,o.external_key) o.*
          FROM fra.p3_observations o JOIN fra.p3_sources s USING(namespace,source)
          WHERE o.namespace=:ns AND o.match_id=:match AND o.kind='FACTOR'
            AND o.observed_at<=:cutoff AND o.available_at<=:cutoff
            AND s.enabled AND (NOT :for_llm OR s.llm_allowed)
          ORDER BY o.source,o.external_key,o.observed_at DESC,o.id DESC
        ) o JOIN fra.p3_sources s USING(namespace,source) WHERE true {LOTTERY_FRESH}
        ORDER BY o.observed_at DESC,o.id LIMIT 64
    """, ns=target.namespace, match=target.match_id, cutoff=target.cutoff, point=target.cutoff,
        for_llm=for_llm)
    answer: list[Evidence] = []
    for row in selected:
        evidence = FactorObservation.model_validate(row["body"])
        if (
            evidence.revoked or not evidence.allowed_value or evidence.event_at > target.cutoff
            or (evidence.published_at is not None and evidence.published_at > target.cutoff)
            or evidence.factor == "NEWS" and evidence.published_at is None
            or evidence.team_id not in {target.home_id, target.away_id}
            or json_hash(row["body"]) != row["sha256"]
        ):
            continue
        inference = evidence.factor in {"NEWS", "TACTICS"} or evidence.value in {
            "EXPECTED_STARTER", "REPORTED_ABSENT", "UNKNOWN",
        }
        if evidence.value == "UNKNOWN":
            continue
        answer.append(Evidence(
            id=row["id"], factor=evidence.factor, source=row["source"],
            observed_at=row["observed_at"], available_at=row["available_at"],
            published_at=evidence.published_at, event_at=evidence.event_at,
            team="HOME" if evidence.team_id == target.home_id else "AWAY",
            player=evidence.player_id, values={"value": evidence.value},
            classification="INFERENCE" if inference else "FACT",
        ))
        if len(answer) == 24:
            break
    return answer


def lottery_identity(
    conn: Connection, ns: Namespace, match: UUID, cutoff: datetime, kickoff: datetime,
) -> list[dict[str, Any]]:
    current = rows(conn, f"""
        SELECT o.id,o.source,o.external_key,o.body->>'official_number' AS official_number,
          o.body->>'business_date' AS business_date,o.observed_at,
          o.body->>'sale'='OPEN' AND o.body->>'status'='SCHEDULED'
            AND (o.body->>'kickoff')::timestamptz=:kickoff
            AND COALESCE((o.body->>'sales_start')::timestamptz<=:point,true)
            AND COALESCE((o.body->>'sales_end')::timestamptz>:point,true) AS is_open
        FROM ({LOTTERY_CURRENT}) o {LINK}
        WHERE l.state='MATCHED' AND l.match_id=:match
        ORDER BY o.source,o.external_key
    """, ns=ns, match=match, point=cutoff, kickoff=kickoff)
    if any(not row["is_open"] for row in current):
        return []
    return [{key: value for key, value in row.items() if key != "is_open"} for row in current[:10]]



class TrustedWorker:
    def __init__(
        self, engine: Engine, history: Engine, config: P3Settings, predict: ModelRunner,
        feeds: tuple[Feed, ...] = (), runner: FeedRunner | None = None,
    ) -> None:
        self.engine, self.history, self.config, self.predict = engine, history, config, predict
        self.feeds, self.runner = feeds, runner

    def process(self) -> bool:
        item = claim(self.engine, self.config, agent=False)
        if not item:
            return False
        try:
            if item["kind"] == "SOURCE_REFRESH":
                self._refresh(item)
            elif item["statistics"] is not None:
                self._publish(item)
            else:
                self._prepare(item)
        except InputError as error:
            state = "EXPIRED" if error.code in {"P3_DEADLINE", "P3_SNAPSHOT_EXPIRED"} else (
                "BLOCKED" if error.code in {
                    "P3_SOURCE_UNAUTHORIZED", "P3_SCHEDULE_UNAVAILABLE",
                    "P3_SCHEDULE_CHANGED", "PIT_UNKNOWN_TARGET_SCHEDULE",
                    "P3_FIXTURE_SOURCE_STALE", "P3_LOTTERY_SOURCE_STALE",
                    "P3_FIXTURE_EGRESS_NOT_AUTHORIZED", "P3_NATIVE_ACCESS_NOT_CONFIGURED",
                } else "FAILED"
            )
            with self.engine.begin() as conn:
                if fenced(conn, item, "RUNNING"):
                    transition(conn, item, state, error=error.code)
        return True

    def _refresh(self, item: dict[str, Any]) -> None:
        if self.runner is None:
            raise InputError("P3_SOURCE_UNAUTHORIZED")
        selected = [f for f in self.feeds if not item["source"] or f.key == item["source"]]
        if not selected:
            raise InputError("P3_SOURCE_UNAUTHORIZED")
        errors = []
        completed = 0
        for feed in selected:
            with self.engine.begin() as conn:
                if not fenced(conn, item, "RUNNING"):
                    return
            try:
                self.runner.refresh(feed)
                completed += 1
            except InputError as fault:
                errors.append(fault.code)
        if not completed:
            raise InputError(errors[0])
        with self.engine.begin() as conn:
            if fenced(conn, item, "RUNNING"):
                transition(conn, item, "PARTIAL" if errors else "SUCCEEDED",
                           error=errors[0] if errors else None)

    def _check_automatic(
        self, conn: Connection, item: dict[str, Any], kickoff: datetime,
    ) -> None:
        if item["idem_key"].startswith("daily-"):
            now = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
            for point in (item["cutoff"], now):
                if not lottery_identity(conn, self.config.namespace, item["match_id"],
                                        point, kickoff):
                    raise InputError("P3_LOTTERY_SOURCE_STALE")

    def _prepare(self, item: dict[str, Any]) -> None:
        config, ns = self.config, self.config.namespace
        with self.history.connect() as history, self.engine.connect() as operational:
            context = schedule(
                history, operational, ns, item["match_id"], for_llm=item["ai"],
            )
        kickoff = context["kickoff_utc"]
        deadline = kickoff - timedelta(minutes=config.buffer_minutes)
        with self.engine.begin() as conn:
            if not fenced(conn, item, "RUNNING"):
                return
            self._check_automatic(conn, item, kickoff)
            now = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
            if item["cutoff"] >= deadline or now >= deadline:
                raise InputError("P3_DEADLINE")
            conn.execute(text("""
                UPDATE fra.p3_items SET deadline=:deadline,kickoff=:kickoff WHERE id=:id
            """), dict(deadline=deadline, kickoff=kickoff, id=item["id"]))
        catalog = PublicationCatalog.load(config.receipts)
        query = PitQuery(
            target_match_id=item["match_id"], cutoff=item["cutoff"], mode="LIVE", namespace=ns,
        )
        snapshot = freeze_training(self.history, query, context["competition_key"], catalog)
        if item["ai"]:
            with self.history.connect() as history, self.engine.connect() as operational:
                check_training_egress(history, operational, ns, [
                    ref.version_id for ref in snapshot.envelope.audit.training_results
                ])
        target = snapshot.envelope.features.target
        if target.schedule.kickoff_utc != kickoff:
            raise InputError("P3_SCHEDULE_CHANGED")
        links = {"match_id": target.match_id, "cutoff": target.cutoff}
        sha, _ = address("feature_snapshots", ns, {"links": links, "payload": snapshot.content})
        with self.engine.begin() as conn:
            if not fenced(conn, item, "RUNNING"):
                return
            if conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one() >= deadline:
                raise InputError("P3_DEADLINE")
            identifier = write_training_snapshot(conn, ns, snapshot.content, **links)
            conn.execute(text("""
                INSERT INTO fra.p3_proofs
                (snapshot_id,namespace,match_id,cutoff,kickoff,deadline,sha256,
                 mode,policy,admission_version)
                VALUES (:id,:ns,:match,:cutoff,:kickoff,:deadline,:sha,
                     'LIVE','p1-strict-v1','p3-pit-v1')
                ON CONFLICT DO NOTHING
            """), dict(id=identifier, ns=ns, match=target.match_id, cutoff=target.cutoff,
                       kickoff=kickoff, deadline=deadline, sha=sha))
            projected = collect_factors(conn, snapshot, for_llm=item["ai"])
            historical = historical_form(snapshot)
            projected.extend(historical)
        statistics = self.predict(PredictionRequest(
            code_commit=config.code_commit, snapshot=snapshot.envelope,
        ))
        with self.engine.begin() as conn:
            if not fenced(conn, item, "RUNNING"):
                return
            if item["ai"]:
                winners = set()
                model_values = {}
                for family in FAMILIES:
                    wdl = statistics[family]["probabilities"]["derived"]["wdl_home_draw_away"]
                    winners.add(max(range(3), key=lambda index: wdl[index]))
                    for outcome, value in zip(("home", "draw", "away"), wdl, strict=True):
                        model_values[f"{family.lower()}_{outcome}"] = value
                # The full distribution and training bundle remain outside the Agent process.
                projected.append(Evidence.model_validate({
                    "id": uuid5(NAMESPACE_URL, f"fra/p3r1/models/{item['id']}"),
                    "factor": "MODEL", "source": "p3-frozen-models", "team": "MATCH",
                    "observed_at": target.cutoff, "available_at": target.cutoff,
                    "values": {**model_values, "winner_count": len(winners)},
                    "classification": "FACT",
                }))
                confirmed = lottery_identity(conn, ns, target.match_id, target.cutoff, kickoff)
                for listing in confirmed[:2]:
                    quoted = one(conn, """
                        SELECT o.id,o.source,o.observed_at,o.available_at,o.body
                        FROM fra.p3_observations o JOIN fra.p3_sources s USING(namespace,source)
                        WHERE o.namespace=:ns AND o.source=:source AND o.kind='MARKET'
                          AND s.enabled AND s.llm_allowed
                          AND CONCAT(o.body->>'business_date',':',o.body->>'source_event_id')=:key
                          AND o.observed_at<=:cutoff AND o.available_at<=:cutoff
                        ORDER BY o.observed_at DESC,o.id LIMIT 1
                    """, ns=ns, source=listing["source"], key=listing["external_key"],
                        cutoff=target.cutoff)
                    if quoted:
                        market_options = quoted["body"]["options"]
                        prices = {}
                        if quoted["body"]["play"] == "WDL":
                            prices = {
                                f"sp_{name}": float(Decimal(market_options[key]))
                                for key, name in (("H", "home"), ("D", "draw"), ("A", "away"))
                                if key in market_options
                            }
                        projected.append(Evidence.model_validate(dict(
                            id=quoted["id"], factor="MARKET", source=quoted["source"], team="MATCH",
                            observed_at=quoted["observed_at"], available_at=quoted["available_at"],
                            values={"market_options": len(quoted["body"]["options"]),
                                    "market_complete": int(quoted["body"]["complete"]),
                                    **prices},
                            classification="FACT",
                        )))
            inp = AgentInput(
                run_id=item["id"], match_id=target.match_id, namespace=ns,
                cutoff=target.cutoff, deadline=deadline, evidence=tuple(projected),
                competition=target.competition, season=target.season, kickoff=kickoff,
                neutral=target.schedule.neutral, home_id=target.home_id, away_id=target.away_id,
            )
            conn.execute(text("""
                INSERT INTO fra.p3_agent_inputs(item_id,namespace,deadline,body)
                VALUES (:id,:ns,:deadline,CAST(:body AS jsonb)) ON CONFLICT DO NOTHING
            """), dict(id=item["id"], ns=ns, deadline=deadline, body=inp.model_dump_json()))
            meta = {
                key: {name: value[name] for name in (
                    "prediction_id", "model_id", "effective_family", "parameters_sha256",
                    "distribution_sha256", "fallback", "cold_start", "observations", "team_counts",
                )}
                for key, value in statistics.items()
            }
            if set(meta) != set(FAMILIES):
                raise InputError("P3_PREDICTOR_INCOMPLETE")
            conn.execute(text("""
                UPDATE fra.p3_items SET snapshot_id=:snap,statistics=CAST(:stats AS jsonb)
                WHERE id=:id
            """), dict(snap=identifier, id=item["id"], stats=json_text(meta)))
            event(conn, item["id"], item["attempt"], "STATISTICS_FROZEN")
            transition(conn, item, "READY" if item["ai"] else "ANALYZED")

    def _publish(self, item: dict[str, Any]) -> None:
        ns = self.config.namespace
        with self.history.connect() as history, self.engine.connect() as operational:
            context = schedule(
                history, operational, ns, item["match_id"], for_llm=item["ai"],
            )
        if context["kickoff_utc"] != item["kickoff"]:
            raise InputError("P3_SCHEDULE_CHANGED")
        with self.engine.begin() as conn:
            if not fenced(conn, item, "RUNNING"):
                return
            now = conn.exec_driver_sql("SELECT clock_timestamp()").scalar_one()
            if now >= item["deadline"]:
                raise InputError("P3_DEADLINE")
            self._check_automatic(conn, item, item["kickoff"])
            inp = one(conn, """
                SELECT body FROM fra.p3_agent_inputs WHERE item_id=:id AND namespace=:ns
            """, id=item["id"], ns=ns)
            if inp is None:
                raise InputError("P3_AGENT_INPUT_MISSING")
            projected = AgentInput.model_validate(inp["body"])
            sources = {row.source for row in projected.evidence
                       if row.factor not in {"FORM", "MODEL"}}
            healthy = {
                row["source"] for row in rows(conn, """
                    SELECT source FROM fra.p3_sources WHERE namespace=:ns AND source=ANY(:sources)
                      AND enabled AND (NOT :ai OR llm_allowed) AND last_error IS NULL
                """, ns=ns, sources=list(sources), ai=item["ai"])
            }
            invalid = {row.id for row in projected.evidence
                       if row.factor not in {"FORM", "MODEL"} and row.source not in healthy}
            projected = projected.model_copy(update={
                "evidence": tuple(row for row in projected.evidence if row.id not in invalid),
            })
            checkpoints = rows(conn, """
                SELECT DISTINCT ON (node) body FROM fra.p3_checkpoints
                WHERE item_id=:id AND attempt<=:attempt ORDER BY node,attempt DESC
            """, id=item["id"], attempt=item["attempt"])
            claims = []
            failing = []
            substantive = set()
            parsed_nodes = [NodeResult.model_validate(row["body"]) for row in checkpoints]
            nodes = {result.node: result for result in parsed_nodes}
            node_audit = {}
            for key in NODES:
                node = nodes.get(key)
                if node is None:
                    continue
                acceptable = resolve(projected, key)
                if node.error:
                    failing.append(node.error)
                publication_error = None
                diagnostics = list(node.diagnostics)
                for index, analysis in enumerate(node.analyses):
                    refs = (*analysis.evidence_refs, *analysis.counter_evidence_refs)
                    try:
                        if any(ref in invalid for ref in refs):
                            raise ClaimRejected("SOURCE_REVOKED")
                        validated = verify(analysis, acceptable, key, projected, node.model)
                    except ClaimRejected as error:
                        publication_error = (
                            "P3_SOURCE_EVIDENCE_REVOKED" if error.reason == "SOURCE_REVOKED"
                            else error.code
                        )
                        failing.append(publication_error)
                        diagnostics.append(Diagnostic(
                            category="EVIDENCE", stage="PUBLICATION", index=index,
                            field=error.field, mechanism=analysis.mechanism, reason=error.reason,
                        ))
                        continue
                    if analysis.kind == "INFERENCE" and node.substantive and (
                        ns != Namespace.REAL or key != "TACTICS"
                        or analysis.mechanism == "STYLE_CONTRAST"
                    ):
                        substantive.add(key)
                    if analysis.evidence_refs:
                        ev = acceptable[analysis.evidence_refs[0]]
                        validated.update(evidence_id=str(ev.id), team=ev.team,
                                         factor=ev.factor, values=ev.values)
                    claims.append(validated)
                node_audit[key] = {
                    "quality": "EVIDENCE_REJECTED" if publication_error else node.quality,
                    "error": publication_error or node.error,
                    "repair": node.repair, "repair_error": node.repair_error,
                    "prompt_version": node.prompt_version, "schema_version": node.schema_version,
                    "diagnostics": [issue.model_dump(mode="json") for issue in diagnostics],
                }
                if ns == Namespace.REAL and key == "TACTICS" and key not in substantive:
                    node_audit[key]["tactical_coverage"] = "INSUFFICIENT_CONFIRMED_STYLE_EVIDENCE"
                if not any(claim["node"] == key for claim in claims):
                    claims.append({"node": key, "kind": "UNKNOWN",
                                   "statement": "该专项未得到可核验结论。"})
            used = rows(conn, """
                SELECT provider,model,count(*) AS calls,
                    COALESCE(sum(input_tokens),0) AS known_input_tokens,
                    COALESCE(sum(output_tokens),0) AS known_output_tokens,
                    count(*) FILTER (WHERE input_tokens IS NULL OR output_tokens IS NULL)
                        AS unknown_usage,
                    sum(reserved_cost_micros) AS reserved_cost_micros
                FROM fra.p3_attempts WHERE item_id=:id GROUP BY provider,model
                ORDER BY provider,model
            """, id=item["id"])
            complete = bool(item["ai"] and substantive == set(NODES) and used and not failing)
            if not item["ai"] or not used and "P3_PROVIDER_NOT_AUTHORIZED" in failing:
                research_status = "STATISTICS_ONLY"
            elif failing:
                if any(claim["kind"] != "UNKNOWN" for claim in claims):
                    research_status = "PARTIALLY_COMPLETE"
                elif "P3_CLAIM_SCHEMA" in failing:
                    research_status = "OUTPUT_INVALID"
                elif {"P3_CLAIM_UNSUPPORTED", "P3_CLAIM_DUPLICATE",
                      "P3_SOURCE_EVIDENCE_REVOKED"}.intersection(failing):
                    research_status = "EVIDENCE_REJECTED"
                else:
                    research_status = "CALL_FAILED"
            else:
                research_status = "COMPLETE" if complete else "EVIDENCE_INSUFFICIENT"
            confirmed = lottery_identity(
                conn, ns, item["match_id"], item["cutoff"], item["kickoff"]
            )
            market = []
            for listing in confirmed:
                for row in rows(conn, """
                    SELECT DISTINCT ON (external_key) id,source,body,observed_at
                    FROM fra.p3_observations
                    WHERE namespace=:ns AND source=:source AND kind='MARKET'
                      AND body->>'business_date'=:day
                      AND CONCAT(body->>'business_date',':',body->>'source_event_id')=:key
                      AND observed_at<=:cutoff AND available_at<=:cutoff
                    ORDER BY external_key,observed_at DESC,id DESC LIMIT 24
                """, ns=ns, source=listing["source"], day=listing["business_date"],
                    key=listing["external_key"], cutoff=item["cutoff"]):
                    market.append(dict(row))
            predictions = {}
            for family in FAMILIES:
                value = item["statistics"][family]
                result = read(conn, "predictions", ns, UUID(value["prediction_id"]))
                payload = result["content"]["payload"]
                if (
                    result["family"] != family or result["snapshot_id"] != item["snapshot_id"]
                    or result["match_id"] != item["match_id"] or result["cutoff"] != item["cutoff"]
                    or result["model_id"] != UUID(value["model_id"])
                    or payload["distribution_sha256"] != value["distribution_sha256"]
                    or json_hash(payload["distribution"]) != value["distribution_sha256"]
                ):
                    raise InputError("P3_PREDICTION_LINK_MISMATCH")
                predictions[family] = {**value, "distribution": payload["distribution"]}
            legacy_prompt = (LEGACY_DEEPSEEK_PROMPT_VERSION if any(
                row["provider"] == "DEEPSEEK" for row in used
            ) else LEGACY_PROMPT_VERSION)
            versions = {node.prompt_version or legacy_prompt for node in nodes.values()}
            prompt_version = next(iter(versions)) if len(versions) == 1 else (
                "mixed" if versions else legacy_prompt
            )
            body_schema = {node.schema_version for node in nodes.values()}
            schema_version = next(iter(body_schema)) if len(body_schema) == 1 else None
            body = {
                "status": research_status,
                "mode": "LIVE", "namespace": ns, "prompt_version": prompt_version,
                "schema_version": schema_version, "node_audit": node_audit,
                "data_policy": "p3-pit-v1", "job_id": item["job_id"],
                "teams": [context["home"], context["away"]],
                "competition": context["competition_key"], "kickoff": item["kickoff"],
                "deadline": item["deadline"], "predictions": predictions,
                "lottery": confirmed, "market": market, "claims": claims,
                "provider_usage": [dict(row) for row in used],
                "evidence": [row.model_dump(mode="json") for row in projected.evidence],
                "limitations": sorted(set(failing)) or (
                    [] if complete else ["P3_EVIDENCE_INSUFFICIENT"] if item["ai"]
                    else ["P3_STATISTICS_REQUESTED"]
                ),
            }
            # Recheck after assembling to prevent publishing during a deadline crossing.
            frozen = one(conn, """
                INSERT INTO fra.p3_reports
                (item_id,namespace,match_id,cutoff,snapshot_id,body,sha256,created_at)
                SELECT :id,:ns,:match,:cutoff,:snap,CAST(:body AS jsonb),:sha,point
                FROM (SELECT clock_timestamp() AS point) now WHERE point<:deadline
                ON CONFLICT DO NOTHING RETURNING item_id
            """, id=item["id"], ns=ns, match=item["match_id"], cutoff=item["cutoff"],
                snap=item["snapshot_id"], body=json_text(body), sha=json_hash(body),
                deadline=item["deadline"])
            if not frozen:
                raise InputError("P3_DEADLINE")
            transition(conn, item, "PARTIAL" if failing else "SUCCEEDED")


class AgentWorker:
    def __init__(
        self, engine: Engine, config: P3Settings,
        service_factory: Callable[[P3Settings], Any] = provider,
    ) -> None:
        self.engine, self.config, self.service_factory = engine, config, service_factory

    def process(self) -> bool:
        # A non-pooled session lock keeps the service's total graph concurrency at one.
        with self.engine.connect() as lock:
            allowed = lock.exec_driver_sql("SELECT pg_try_advisory_lock(801109)").scalar_one()
            if not allowed:
                return False
            try:
                return self._run()
            finally:
                lock.exec_driver_sql("SELECT pg_advisory_unlock(801109)")

    def _run(self) -> bool:
        item = claim(self.engine, self.config, agent=True)
        if not item:
            return False
        with self.engine.connect() as conn:
            inp = one(conn, """
                SELECT body FROM fra.p3_agent_inputs WHERE item_id=:id AND namespace=:ns
            """, id=item["id"], ns=self.config.namespace)
        if not inp:
            with self.engine.begin() as conn:
                if fenced(conn, item, "AGENT"):
                    transition(conn, item, "ANALYZED", agent=True, error="P3_AGENT_INPUT_MISSING")
            return True
        inputs = AgentInput.model_validate(inp["body"])

        def checkpoint(node: Node, compute: Callable[[], NodeResult]) -> NodeResult:
            with self.engine.connect() as conn:
                old = one(conn, """
                    SELECT body FROM fra.p3_checkpoints WHERE item_id=:id AND node=:node
                     AND body->>'error' IS NULL ORDER BY attempt DESC LIMIT 1
                """, id=item["id"], node=node)
            output = NodeResult.model_validate(old["body"]) if old else compute()
            with self.engine.begin() as conn:
                if not fenced(conn, item, "AGENT"):
                    raise InputError("P3_AGENT_FENCE_OR_DEADLINE")
                conn.execute(text("""
                    INSERT INTO fra.p3_checkpoints(item_id,attempt,node,body)
                    VALUES (:id,:attempt,:node,CAST(:body AS jsonb)) ON CONFLICT DO NOTHING
                """), dict(id=item["id"], attempt=item["attempt"], node=node,
                           body=output.model_dump_json()))
                event(conn, item["id"], item["attempt"], node, output.error)
            return output
        try:
            try:
                service = self.service_factory(self.config)
            except InputError as error:
                for node in NODES:
                    unavailable = NodeResult(node=node, selections=(), error=error.code)
                    checkpoint(node, partial(NodeResult.model_validate, unavailable))
            else:
                ResearchAgent(
                    service, AttemptBudget(self.engine, self.config), checkpoint, item["attempt"],
                ).run(inputs)
        except InputError:
            return True
        with self.engine.begin() as conn:
            if fenced(conn, item, "AGENT"):
                transition(conn, item, "ANALYZED", agent=True)
        return True
