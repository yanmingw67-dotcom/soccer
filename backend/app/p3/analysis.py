"""Validate model-authored propositions and render only their verified meaning."""

from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from backend.app.ingest.contracts import Contract, InputError
from backend.app.p3.evidence import AgentInput, Evidence, EvidenceFactor, Node

Direction = Literal["HOME", "AWAY", "NEUTRAL", "UNCLEAR"]
Mechanism = Literal[
    "OBSERVATION", "FORM_EDGE", "RECOVERY_EDGE", "AVAILABILITY_RISK", "AVAILABILITY_CONFLICT",
    "STYLE_CONTRAST", "RANK_EDGE", "QUALIFICATION_PRESSURE", "MARKET_CONTEXT",
    "MODEL_DISAGREEMENT", "MISSING",
]
Missing = Literal["opponent_quality", "current_lineup", "verified_injury", "match_conditions",
                  "confirmed_tactics", "qualification_rules", "market_coverage", "sample_size"]
NODES: tuple[Node, ...] = ("FORM", "SQUAD", "TACTICS", "SYNTHESIS")
FACTORS = {
    "FORM": {"FORM", "XG"},
    "SQUAD": {"LINEUP", "INJURY"},
    "TACTICS": {"TACTICS", "RANK", "NEWS"},
    "SYNTHESIS": {"FORM", "XG", "LINEUP", "INJURY", "TACTICS", "RANK", "NEWS", "MODEL", "MARKET"},
}
FACT_LABELS = {
    "CONFIRMED_STARTER": "已确认首发", "CONFIRMED_ABSENT": "已确认缺阵",
    "EXPECTED_STARTER": "预计首发", "REPORTED_ABSENT": "有缺阵报道",
    "PRESSING": "压迫", "LOW_BLOCK": "低位防守", "ROTATION": "轮换",
    "QUALIFICATION_POSSIBLE": "可能涉及晋级条件",
}


class Analysis(Contract):
    factor_key: EvidenceFactor
    kind: Literal["FACT", "INFERENCE", "UNKNOWN"]
    mechanism: Mechanism
    evidence_refs: tuple[UUID, ...] = Field(default=(), max_length=4)
    counter_evidence_refs: tuple[UUID, ...] = Field(default=(), max_length=4)
    direction: Direction = "UNCLEAR"
    confidence: Literal["LOW", "MEDIUM", "HIGH", "UNKNOWN"] = "UNKNOWN"
    missing_fields: tuple[Missing, ...] = Field(default=(), max_length=8)


def resolve(inputs: AgentInput, node: Node) -> dict[UUID, Evidence]:
    return {
        row.id: row for row in inputs.evidence
        if row.factor in FACTORS[node] and row.observed_at <= inputs.cutoff
        and row.available_at <= inputs.cutoff
        and (row.event_at is None or row.event_at <= inputs.cutoff)
        and (row.published_at is None or row.published_at <= inputs.cutoff)
    }


def require(condition: bool) -> None:
    if not condition:
        raise InputError("P3_CLAIM_UNSUPPORTED")


def number(row: Evidence, name: str) -> float:
    value = next((value for key, value in row.values.items() if key == name), None)
    if not isinstance(value, (float, int)):
        raise InputError("P3_CLAIM_UNSUPPORTED")
    return value


def observation(row: Evidence) -> str:
    side = {"HOME": "主队", "AWAY": "客队", "MATCH": "赛事"}[row.team]
    if row.factor == "FORM":
        return (f"{side}近期合格样本 {row.values['matches']} 场，"
                f"进球 {row.values.get('goals_for', '未知')}，"
                f"失球 {row.values.get('goals_against', '未知')}。")
    if row.factor == "MODEL":
        return "统计模型只读结果已冻结，详见独立概率面板。"
    if row.factor == "MARKET":
        return "获准的赛前市场快照已记录，所列价格未校准为真实概率。"
    value = row.values.get("value", "UNKNOWN")
    label = FACT_LABELS.get(str(value), str(value))
    unit = " 名" if row.factor == "RANK" else "（xG 百分单位）" if row.factor == "XG" else ""
    return f"{side}来源记录为{label}{unit}。"


def interpretation(
    claim: Analysis, support: list[Evidence], counter: list[Evidence],
) -> tuple[str, str, tuple[Missing, ...]]:
    a = support[0]
    tag = claim.mechanism
    if tag in {"FORM_EDGE", "RECOVERY_EDGE", "RANK_EDGE"}:
        require(len(support) == 2 and {r.team for r in support} == {"HOME", "AWAY"})
        b = support[1]
        if tag == "FORM_EDGE":
            require(a.factor == b.factor == "FORM")
            values = [(number(r, "goals_for") - number(r, "goals_against"))
                      / max(1, number(r, "matches")) for r in support]
            verdict = "近期表现提供倾向"
            explanation = "使用同范围近期场均净胜球比较；对手质量会改变解读。"
            gaps: tuple[Missing, ...] = ("opponent_quality", "sample_size")
        elif tag == "RECOVERY_EDGE":
            require(a.factor == b.factor == "FORM")
            values = [number(r, "rest_days_upper_bound") for r in support]
            require(abs(values[0] - values[1]) > 1)
            verdict = "可能有更长准备周期"
            explanation = "日级赛程只能估算休息区间，周期与比赛强度并非等价。"
            gaps = ("match_conditions",)
        else:
            require(a.factor == b.factor == "RANK" and a.source == b.source)
            values = [-number(r, "value") for r in support]
            verdict = "赛前排名提供相对位置线索"
            explanation = "同来源更高排名支持相对位置判断，赛程难度可能造成差异。"
            gaps = ("opponent_quality",)
        favored = a.team if values[0] > values[1] else b.team
        require(values[0] != values[1] and claim.direction == favored)
        require(all(r.factor in {"FORM", "TACTICS", "RANK", "MODEL"} for r in counter))
        if counter:
            explanation += "所列反证提供另一种解释，不能将该倾向直接写入模型。"
        return f"{'主队' if favored == 'HOME' else '客队'}{verdict}。", explanation, gaps
    if tag in {"AVAILABILITY_CONFLICT", "AVAILABILITY_RISK"}:
        require(len(support) == 1 and a.factor == "INJURY" and a.player is not None)
        require(a.values["value"] in {"CONFIRMED_ABSENT", "REPORTED_ABSENT"})
        require(all(r.factor == "LINEUP" and r.player == a.player and r.team == a.team
                    and r.values["value"] in {"EXPECTED_STARTER", "CONFIRMED_STARTER"}
                    for r in counter))
        if tag == "AVAILABILITY_CONFLICT":
            require(bool(counter) and claim.direction == "UNCLEAR")
            return ("同一球员的缺阵信息与首发信息存在冲突。",
                    "伤停和名单对同一球员给出不同信号；公告更新或不同发布口径均可能解释矛盾。",
                    ("current_lineup", "verified_injury"))
        require(claim.direction == ("AWAY" if a.team == "HOME" else "HOME"))
        return ("该队阵容连续性可能受影响。",
                "缺阵提示轮换或替代方案的不确定性，现有资料无法量化球员影响。", ("current_lineup",))
    if tag == "STYLE_CONTRAST":
        require(len(support) == 2 and claim.direction in {"NEUTRAL", "UNCLEAR"})
        require(all(r.factor == "TACTICS" for r in support)
                and {r.team for r in support} == {"HOME", "AWAY"}
                and {r.values["value"] for r in support} == {"PRESSING", "LOW_BLOCK"})
        require(all(r.factor == "TACTICS" and r.values["value"] == "ROTATION" for r in counter))
        return ("压迫与低位防守若延续，出球和反击可能成为关键环节。",
                "两个赛前战术信号支持风格对照；人员轮换或临场部署可改变对位。",
                ("confirmed_tactics",))
    if tag == "QUALIFICATION_PRESSURE":
        require(len(support) == 1 and a.factor == "NEWS" and not counter
                and a.values["value"] == "QUALIFICATION_POSSIBLE" and claim.direction == "UNCLEAR")
        return ("晋级形势可能影响比赛目标。", "已知线索未覆盖规则和实时积分，无法确认具体目标。",
                ("qualification_rules",))
    if tag == "MARKET_CONTEXT":
        require(a.factor == "MARKET" and len(support) == 1 and not counter
                and claim.direction == "NEUTRAL")
        return ("市场快照只提供外部价格背景。", "覆盖和流动性未知，价格不代表可校准胜率。",
                ("market_coverage",))
    if tag == "MODEL_DISAGREEMENT":
        require(a.factor == "MODEL" and len(support) == 1 and not counter
                and number(a, "winner_count") > 1 and claim.direction == "UNCLEAR")
        return ("不同统计模型的领先方向并不一致。",
                "只读模型结果给出不同的领先方向；须保留统计模型选择带来的不确定性。",
                ("sample_size",))
    raise InputError("P3_CLAIM_UNSUPPORTED")


def verify(
    claim: Analysis, allowed: dict[UUID, Evidence], node: Node, inputs: AgentInput,
    model: str,
) -> dict[str, Any]:
    refs = (*claim.evidence_refs, *claim.counter_evidence_refs)
    require(len(set(refs)) == len(refs) and all(ref in allowed for ref in refs))
    require(claim.factor_key in FACTORS[node])
    support = [allowed[ref] for ref in claim.evidence_refs]
    counter = [allowed[ref] for ref in claim.counter_evidence_refs]
    gaps = claim.missing_fields
    if claim.kind == "UNKNOWN":
        require(not refs and claim.mechanism == "MISSING" and claim.direction == "UNCLEAR"
                and claim.confidence == "UNKNOWN" and bool(gaps))
        statement, rationale = "当前证据不足，保留未知。", "需补齐所列信息后再检验。"
    elif claim.kind == "FACT":
        require(len(support) == 1 and support[0].classification == "FACT" and not counter
                and claim.mechanism == "OBSERVATION" and claim.direction == "NEUTRAL"
                and support[0].factor == claim.factor_key and claim.confidence != "UNKNOWN")
        statement, rationale = observation(support[0]), "由已核验的来源字段及观测时点直接支持。"
    else:
        require(bool(support) and support[0].factor == claim.factor_key
                and claim.confidence == "LOW")
        statement, rationale, required = interpretation(claim, support, counter)
        gaps = tuple(dict.fromkeys((*gaps, *required)))
    body = claim.model_dump(mode="json")
    body["missing_fields"] = gaps
    body.update(node=node, match_id=inputs.match_id, cutoff=inputs.cutoff,
                model_version=model, statement=statement, rationale=rationale)
    return body
