export type Namespace = 'REAL' | 'TEST' | 'SIMULATED';
export type Model = 'B0' | 'B1' | 'B2';
export type Page = 'fixtures' | 'archive' | 'jobs' | 'sources';
export type Match = {
  id: string; home: string; away: string; competition: string;
  status: string; kickoff: string | null; deadline: string | null; eligible: boolean;
};
export type Lottery = {
  current_confirmed?: boolean;
  source: string; external_key: string; state: string | null; match_id: string | null;
  observed_at: string; reason: string | null; candidates: string[];
  body: { official_number: string; business_date: string; league: string; home: string;
    away: string; kickoff: string | null; sale: string; status: string };
};
export type Job = {
  id: string; kind: string; state: string; created_at: string;
  items?: { id: string; match_id: string; state: string; attempt: number;
    error_code: string | null; deadline: string | null; updated_at: string }[];
  events?: { item_id: string; state: string; at: string; attempt: number; error_code: string }[];
};
export type Entry = {
  item_id: string; match_id: string; cutoff: string; created_at: string; status: string;
  namespace: Namespace; teams: [string, string]; competition: string; sha256: string;
};
export type Baseline = {
  prediction_id: string; effective_family: Model; fallback: string | null;
  cold_start: boolean; parameters_sha256: string; distribution_sha256: string; observations?: number;
  distribution: {
    grid: number[][]; home_rate: number; away_rate: number; tail_mass: number; tail_rule: string;
    derived: { wdl_home_draw_away: number[]; top_scores: [number, number, number][];
      total_goals: number[]; total_tail: number; other_scores: Record<string, number>; [key: string]: unknown };
  };
};
export type Evidence = {
  id: string; factor: string; source: string; team: 'HOME' | 'AWAY' | 'MATCH'; player: string | null;
  available_at: string; observed_at: string; published_at: string | null; values: object;
};
export type Claim = {
  node: string; kind: string; factor?: string; team?: string; evidence_id?: string;
  factor_key?: string; direction?: string; confidence?: string; evidence_refs?: string[];
  counter_evidence_refs?: string[]; missing_fields?: string[]; statement?: string; rationale?: string;
};
export type Report = Entry & {
  body: {
    status: string; teams: [string, string]; competition: string; kickoff: string; deadline: string;
    mode: string; predictions: Record<Model, Baseline>; claims: Claim[]; limitations: string[];
    evidence: Evidence[]; lottery: { official_number: string; source: string; business_date: string }[];
    market: { id: string; source: string; observed_at: string; body: { play: string;
      handicap: number | null; unit: string; options: Record<string, string>; complete: boolean } }[];
  };
};
export type ReplayEntry = {
  id: string; match_id: string; cutoff: string; competition: string; family: Model;
  home: string; away: string; sha256: string;
};
export type Replay = {
  id: string; family: Model; cutoff: string; baseline: Baseline;
  scores: { id: string; as_of: string; metrics: Record<string, number> }[];
};
export type SourceStatus = {
  namespace: Namespace; provider: string; scheduled: boolean;
  usage: Record<string, number>;
  items: { source: string; kind: string; enabled: boolean; connected: boolean;
    llm_allowed: boolean; last_observed: string | null; fresh?: boolean; last_error?: string }[];
};
export type Coverage = { lottery: Record<string, number | null>; global: Record<string, number> };

export const label: Record<string, string> = {
  REAL: '真实', TEST: '测试', SIMULATED: '模拟', OPEN: '开售', CLOSED: '停售',
  SUSPENDED: '暂停销售', CANCELLED: '已取消', SCHEDULED: '待开赛', UNKNOWN: '未知',
  FINISHED: '已完赛', POSTPONED: '延期', MATCHED: '已关联', UNMATCHED: '未关联',
  AMBIGUOUS: '待消歧', REVOKED: '已撤销', QUEUED: '排队中', READY: '等待 AI',
  RUNNING: '运行中', SUCCEEDED: '已完成', PARTIAL: '已降级', FAILED: '失败',
  BLOCKED: '受阻', EXPIRED: '已过期', AGENT: '专项研究中', ANALYZED: '待冻结',
  MATCH_RESEARCH: '单场研究', BATCH_RESEARCH: '批量研究', SOURCE_REFRESH: '刷新数据源',
  STATISTICS_FROZEN: '统计预测已冻结', COMPLETE: '研究完整', STATISTICS_ONLY: '仅统计',
  OUTPUT_INVALID: '输出结构无效', EVIDENCE_REJECTED: '证据校验失败',
  EVIDENCE_INSUFFICIENT: '证据不足', PARTIALLY_COMPLETE: '部分完成', CALL_FAILED: '调用失败',
  LOW: '低', MEDIUM: '中', HIGH: '高', NEUTRAL: '中性', UNCLEAR: '不确定', MATCH: '赛事',
  opponent_quality: '对手实力', current_lineup: '最新确认阵容', verified_injury: '核实伤停',
  match_conditions: '比赛条件', confirmed_tactics: '确认的战术', qualification_rules: '晋级规则',
  market_coverage: '市场覆盖', sample_size: '可比样本量', sample_age_days: '最新样本距截止（天）',
  opponent_points_per_game: '对手历史场均得分', MODEL: '只读统计结果', MARKET: '市场快照',
  LIVE: '真实时钟前瞻', FORM: '球队实力与近期状态', SQUAD: '阵容与伤停',
  TACTICS: '战术与比赛目标', SYNTHESIS: '综合结论', FACT: '事实', INFERENCE: '推断',
  LINEUP: '阵容', INJURY: '伤停', RANK: '排名', NEWS: '赛前消息', XG: '来源 xG',
  HOME: '主队', AWAY: '客队', CONFIRMED_STARTER: '已确认首发', EXPECTED_STARTER: '预计首发',
  CONFIRMED_ABSENT: '已确认缺阵', REPORTED_ABSENT: '媒体报道缺阵', PRESSING: '压迫',
  LOW_BLOCK: '低位防守', ROTATION: '轮换', QUALIFICATION_POSSIBLE: '存在晋级条件',
  matches: '近期场次', home_matches: '主场场次', away_matches: '客场场次', goals_for: '进球',
  goals_against: '失球', home_goals_for: '主场进球', home_goals_against: '主场失球',
  away_goals_for: '客场进球', away_goals_against: '客场失球', rest_days_upper_bound: '间隔上界（天）',
  value: '来源值', LOTTERY: '竞彩足球', FIXTURE: '全球足球', FAKE: '确定性测试模型',
  ENABLED: '已请求启用', DISABLED: '未启用',
};

export function time(value: string | null, utc = false) {
  return value ? new Intl.DateTimeFormat('zh-CN', {
    timeZone: utc ? 'UTC' : 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short',
  }).format(new Date(value)) : '未取得';
}

export const percent = (n: number) => `${(n * 100).toFixed(2)}%`;
export const display = (s?: string | null) => s ? label[s] ?? s : '未取得';

export function client(token: string) {
  return async function request<T>(path: string, method = 'GET', payload?: object): Promise<T> {
    const res = await fetch(`/api/v1${path}`, {
      method, headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: payload ? JSON.stringify(payload) : undefined,
      cache: 'no-store',
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail?.error_code ?? `HTTP_${res.status}`);
    }
    return res.status === 204 ? undefined as T : await res.json() as T;
  };
}
