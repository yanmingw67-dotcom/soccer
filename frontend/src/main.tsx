import { FormEvent, useCallback, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Baseline, Claim, Coverage, Entry, Evidence, Job, Lottery, Match, Model, Page, Report, SourceStatus,
  Replay, ReplayEntry, client, display, percent, time,
} from './model';
import './style.css';

const nav: Record<Page, string> = {
  fixtures: '每日赛事', archive: '预测档案', jobs: '任务管理', sources: '数据源与覆盖',
};
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());

function Pill({ value }: { value: string | null }) {
  return <span className="pill" data-value={value}>{display(value)}</span>;
}

function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem('fra-session') ?? '');
  const [input, setInput] = useState('');
  const [page, setPage] = useState<Page>('fixtures');
  const [status, setStatus] = useState<SourceStatus>();
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [utc, setUtc] = useState(false);
  const [day, setDay] = useState(today);
  const [matches, setMatches] = useState<Match[]>([]);
  const [lottery, setLottery] = useState<Lottery[]>([]);
  const [tab, setTab] = useState<'lottery' | 'global'>('lottery');
  const [selected, setSelected] = useState<string[]>([]);
  const [ai, setAi] = useState(true);
  const [archive, setArchive] = useState<Entry[]>([]);
  const [replayMode, setReplayMode] = useState(false);
  const [replays, setReplays] = useState<ReplayEntry[]>([]);
  const [replay, setReplay] = useState<Replay>();
  const [coverage, setCoverage] = useState<Coverage>();
  const [jobs, setJobs] = useState<Job[]>([]);
  const [job, setJob] = useState<Job>();
  const [report, setReport] = useState<Report>();
  const [review, setReview] = useState<Lottery>();
  const [offset, setOffset] = useState(0);
  const [archiveFilter, setArchiveFilter] = useState({ competition: '', model: '', since: '', match: '' });
  const [busy, setBusy] = useState(false);
  const request = useCallback(<T,>(path: string, method?: string, body?: object) =>
    client(token)<T>(path, method, body), [token]);
  const date = (v: string | null) => time(v, utc);

  const refresh = useCallback(async () => {
    if (!token) return;
    try {
      const range = `limit=50&offset=${offset}`;
      setStatus(await request<SourceStatus>('/sources/status'));
      if (page === 'fixtures') {
        const params = `day=${day}&${range}`;
        const [global, local] = await Promise.all([
          request<{ items: Match[] }>(`/p3/matches?${params}`),
          request<{ items: Lottery[] }>(`/lottery/events?${params}`),
        ]);
        setMatches(global.items); setLottery(local.items);
      } else if (page === 'archive') {
        const filters = Object.entries(archiveFilter).filter(([, v]) => v);
        const query = new URLSearchParams(filters);
        if (replayMode) setReplays((await request<{ items: ReplayEntry[] }>(
          `/p3/replay-predictions?${range}&${query}`)).items);
        else setArchive((await request<{ items: Entry[] }>(`/p3/runs?${range}&${query}`)).items);
      } else if (page === 'jobs') {
        setJobs((await request<{ items: Job[] }>(`/jobs?${range}`)).items);
      } else {
        setCoverage(await request<Coverage>('/coverage'));
      }
      setError('');
    } catch (cause) {
      setError((cause as Error).message);
    }
  }, [archiveFilter, day, offset, page, replayMode, request, token]);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (page !== 'jobs' || !job?.id) return;
    const id = job.id;
    const handle = window.setInterval(() => {
      request<Job>(`/jobs/${id}`).then(setJob).catch(cause => setError(cause.message));
    }, 2000);
    return () => window.clearInterval(handle);
  }, [job?.id, page, request]);

  function login(event: FormEvent) {
    event.preventDefault();
    sessionStorage.setItem('fra-session', input); setToken(input); setInput('');
  }
  function open(next: Page) {
    setPage(next); setOffset(0); setNotice(''); setReport(undefined); setReplay(undefined); setSelected([]);
  }
  async function action(task: () => Promise<void>) {
    setBusy(true); setError('');
    try { await task(); } catch (cause) { setError((cause as Error).message); }
    finally { setBusy(false); }
  }
  async function submit(ids: string[], kind: string) {
    await action(async () => {
      const result = await request<{ id: string }>('/jobs', 'POST', {
        idempotency_key: crypto.randomUUID(), kind, match_ids: ids, ai,
      });
      open('jobs'); setJob(await request<Job>(`/jobs/${result.id}`));
      setNotice('任务已进入队列');
    });
  }
  const openReport = (id: string) => action(async () => {
    setReport(await request<Report>(`/research/runs/${id}`));
  });

  const lotteryEnabled = status?.items.some(source => source.kind === 'LOTTERY' && source.enabled);
  const listed = tab === 'lottery' ? lottery.length : matches.length;
  function select(id: string) {
    setSelected(items => items.includes(id) ? items.filter(item => item !== id) : [...items, id]);
  }
  const buttons = (id: string | null, enabled: boolean, home: string, away: string) => <div className="row-controls">
    {id && <input type="checkbox" aria-label={`选择 ${home} 对 ${away}`} checked={selected.includes(id)}
      disabled={!enabled || busy} onChange={() => select(id)} />}
    <button disabled={!id || !enabled || busy} title={enabled ? '' : '缺少关联或赛前时限已过'}
      onClick={() => id && void submit([id], 'MATCH_RESEARCH')}>研究</button>
  </div>;

  return <div className="shell">
    <aside className="sidebar">
      <div className="brand"><span className="mark" aria-hidden="true"><i /><i /><i /></span>
        <div><strong>FRA</strong><small>足球研究工作台</small></div></div>
      <nav aria-label="工作台">{(Object.entries(nav) as [Page, string][]).map(([key, title]) =>
        <button key={key} aria-current={page === key ? 'page' : undefined} onClick={() => open(key)}>
          <span aria-hidden="true">{({ fixtures: '▤', archive: '◫', jobs: '≡', sources: '◉' })[key]}</span>{title}
        </button>)}</nav>
      <footer>统计预测 · 赛前研究</footer>
    </aside>
    <main>
      <header className="topbar">
        <div>{nav[page]}</div>
        <div className="toolbar">
          {status && <Pill value={status.namespace} />}
          <button onClick={() => setUtc(!utc)}>{utc ? 'UTC' : '北京时间'}</button>
          {token && <button onClick={() => {
            sessionStorage.removeItem('fra-session'); setToken(''); setStatus(undefined);
            setError(''); open('fixtures');
          }}>退出</button>}
        </div>
      </header>
      {!token || error === 'P3_AUTH_REQUIRED' ? <section className="content login">
        <h1>登录工作台</h1>
        <form onSubmit={login}><label>工作台访问令牌<input type="password" value={input}
          onChange={event => setInput(event.target.value)} autoComplete="off" required /></label>
          <button className="primary">登录</button></form>
        {error && <p className="alert" role="alert">令牌无效，请核对后重试。</p>}
      </section> : <section className="content">
        {error && <p className="alert" role="alert">{error}</p>}
        {notice && <p className="notice" role="status">{notice}</p>}
        {report ? <ReportView report={report} date={date} close={() => setReport(undefined)} /> : <>
        {page === 'fixtures' && <>
          <div className="heading"><div><h1>每日赛事</h1><p>按竞彩业务日期查阅开售清单和赛前可研究赛事。</p></div>
            <label>业务日期<input type="date" value={day} onChange={event => {
              setDay(event.target.value); setSelected([]); setOffset(0);
            }} /></label></div>
          {!lotteryEnabled && <div className="source-note"><span className="dot" />竞彩足球来源不可用
            <button onClick={() => open('sources')}>查看数据源</button></div>}
          <div className="section-tools">
            <div className="tabs" aria-label="赛事范围">
              <button aria-pressed={tab === 'lottery'} onClick={() => { setTab('lottery'); setSelected([]); setOffset(0); }}>竞彩足球</button>
              <button aria-pressed={tab === 'global'} onClick={() => { setTab('global'); setSelected([]); setOffset(0); }}>普通研究赛事</button>
            </div>
            <div className="toolbar"><label className="check"><input type="checkbox" checked={ai}
              onChange={event => setAi(event.target.checked)} />运行 AI 研究</label>
              <button className="primary" disabled={!selected.length || busy}
                onClick={() => void submit(selected, 'BATCH_RESEARCH')}>批量研究（{selected.length}）</button></div>
          </div>
          <div className="table-wrap"><table><thead><tr><th>比赛</th><th>开球</th><th>状态</th><th>研究截止</th><th>操作</th></tr></thead>
          <tbody>{tab === 'global' ? matches.map(row => <tr key={row.id} data-match-id={row.id}>
            <td><strong>{row.home} · {row.away}</strong><small>{row.competition}</small></td>
            <td>{date(row.kickoff)}</td><td><Pill value={row.status}/></td><td>{date(row.deadline)}</td>
            <td>{buttons(row.id, row.eligible, row.home, row.away)}</td></tr>) : lottery.map(row => {
              const match = matches.find(item => item.id === row.match_id);
              return <tr key={`${row.source}/${row.external_key}`}><td><strong>{row.body.home} · {row.body.away}</strong>
                <small>{row.body.official_number} · {row.body.league} · {row.source}</small></td>
                <td>{date(row.body.kickoff)}</td><td><Pill value={row.body.sale}/> <Pill value={row.state}/></td>
                <td>{date(match?.deadline ?? null)}</td>
                <td>{buttons(row.match_id, !!match?.eligible && !!row.current_confirmed, row.body.home, row.body.away)}
                  <button className="text-button" onClick={() => setReview(row)}>关联复核</button></td></tr>;
            })}</tbody></table></div>
          {!listed && <div className="empty"><strong>这个日期暂无{tab === 'lottery' ? '竞彩开售记录' : '普通研究赛事'}</strong>
            <p>{tab === 'lottery' ? '已取得的授权开售记录将在这里显示。' : '可切换日期查看已接入赛程。'}</p></div>}
        </>}
        {page === 'archive' && <>
          <h1>预测档案</h1><p>按冻结版本查看前瞻研究与统计分布。</p>
          <div className="tabs">
            <button aria-pressed={!replayMode} onClick={() => { setReplayMode(false); setOffset(0); setReplay(undefined); }}>前瞻研究</button>
            <button aria-pressed={replayMode} onClick={() => { setReplayMode(true); setOffset(0); }}>历史回放</button>
          </div>
          <div className="filters">{Object.entries({ competition: '联赛标识', match: '赛事 ID', since: '预测日期起', model: '模型' }).map(([key, title]) =>
            <label key={key}>{title}{key === 'model' ? <select value={archiveFilter.model} onChange={event =>
              setArchiveFilter({ ...archiveFilter, model: event.target.value })}>
              <option value="">全部</option>{['B0', 'B1', 'B2'].map(value => <option key={value}>{value}</option>)}</select>
              : <input value={archiveFilter[key as keyof typeof archiveFilter]} type={key === 'since' ? 'date' : 'text'}
                onChange={event => setArchiveFilter({ ...archiveFilter, [key]: event.target.value })} />}</label>)}</div>
          {replayMode ? <>
            {replay ? <article>
              <button onClick={() => setReplay(undefined)}>返回历史回放列表</button>
              <h2>历史回放 · {replay.family}</h2><p>预测时点 {date(replay.cutoff)}</p>
              <Probability baseline={replay.baseline}/>
              <h3>既有评分</h3>{replay.scores.length ? replay.scores.map(score =>
                <details key={score.id}><summary>{date(score.as_of)}</summary>
                  <pre>{JSON.stringify(score.metrics, null, 2)}</pre></details>) : <p>暂无既有评分</p>}
            </article> : replays.length ? <div className="records">{replays.map(row =>
              <button key={row.id} onClick={() => void action(async () =>
                setReplay(await request<Replay>(`/p3/replay-predictions/${row.id}`)))}>
                <span><strong>{row.home} · {row.away}</strong><small>{row.competition} · {date(row.cutoff)}</small></span>
                <span>{row.family}</span>
              </button>)}</div> : <div className="empty">暂无历史回放</div>}
          </> : archive.length ? <div className="records">{archive.map(row => <button key={row.item_id} onClick={() => void openReport(row.item_id)}>
            <span><strong>{row.teams.join(' · ')}</strong><small>{row.competition} · {date(row.cutoff)}</small></span>
            <Pill value={row.status} /></button>)}</div> : <div className="empty">暂无已冻结研究</div>}
        </>}
        {page === 'jobs' && <>
          <div className="heading"><div><h1>任务管理</h1><p>查看采集、统计预测和专项研究的运行记录。</p></div>
            <button onClick={() => void refresh()}>刷新列表</button></div>
          <div className="split"><div className="records">{jobs.map(row =>
            <button key={row.id} onClick={() => void action(async () => setJob(await request<Job>(`/jobs/${row.id}`)))}>
              <span><strong>{display(row.kind)}</strong><small>{date(row.created_at)}</small></span><Pill value={row.state}/></button>)}
            {!jobs.length && <div className="empty">暂无任务</div>}</div>
            {job && <section className="inspector" aria-label="任务详情">
              <h2>{display(job.kind)} <Pill value={job.state}/></h2>
              <div className="toolbar">{(['retry', 'cancel'] as const).map(key =>
                <button key={key} disabled={busy} onClick={() => void action(async () => {
                  await request(`/jobs/${job.id}/${key}`, 'POST'); setJob(await request<Job>(`/jobs/${job.id}`)); await refresh();
                })}>{key === 'retry' ? '重试' : '取消待运行项'}</button>)}</div>
              {job.items?.map(row => <div className="task-row" key={row.id}>
                <Pill value={row.state}/> 第 {row.attempt} 次 · {date(row.updated_at)}
                {row.error_code && <small>{row.error_code}</small>}
                {['SUCCEEDED', 'PARTIAL'].includes(row.state) && row.match_id &&
                  <button onClick={() => void openReport(row.id)}>查看冻结报告</button>}</div>)}
              <details><summary>节点与状态记录</summary><ol>{job.events?.map((row, i) =>
                <li key={i}>{date(row.at)} · {display(row.state)} {row.error_code}</li>)}</ol></details>
            </section>}
          </div>
        </>}
        {page === 'sources' && <>
          <div className="heading"><div><h1>数据源与覆盖</h1><p>查看授权范围、连接状态和最近观察时间。</p></div>
            <button disabled={!status?.items.some(row => row.enabled && row.connected) || busy}
              onClick={() => void submit([], 'SOURCE_REFRESH')}>刷新数据源</button></div>
          <div className="metrics"><div><small>已观察到的竞彩赛事</small><strong>{coverage?.lottery.observed_listings ?? '—'}</strong></div>
            <div><small>已关联赛事</small><strong>{coverage?.lottery.matched ?? '—'}</strong></div>
            <div><small>待消歧赛事</small><strong>{coverage?.lottery.ambiguous ?? '—'}</strong></div>
            <div><small>全球赛事实体</small><strong>{coverage?.global.known_matches ?? '—'}</strong></div></div>
          <h2>来源连接</h2>
          {!status?.items.length && <div className="source-note"><span className="dot" />当前命名空间未配置数据源。</div>}
          <div className="records">{status?.items.map(row => <div key={row.source}>
            <span><strong>{row.source}</strong><small>{display(row.kind)} · {date(row.last_observed)}</small></span>
            <span>{row.enabled ? '已授权' : '停用'} · {row.connected ? '连接已验证' : '未验证连接'}
              <small>{row.fresh ? '数据有效' : '数据过期或待核验'}{row.last_error && ` · ${row.last_error}`}</small>
            </span>
          </div>)}</div>
          <h2>模型与调度</h2>
          <p>{display(status?.provider)} · 每日计划{status?.scheduled ? '已启用' : '未启用'}</p>
          <p>当日调用 {status?.usage.calls ?? 0} 次，已知输入 {status?.usage.input_tokens ?? 0} Token，
            已知输出 {status?.usage.output_tokens ?? 0} Token，用量未知 {status?.usage.usage_unknown ?? 0} 次。</p>
          <p>预算预留 {status?.usage.reserved_cost_micros ?? 0} 微单位。</p>
        </>}
        {(page === 'fixtures' || page === 'archive' || page === 'jobs') && <div className="pagination">
          <button disabled={!offset} onClick={() => { setOffset(offset - 50); setSelected([]); }}>上一页</button>
          <span>第 {offset / 50 + 1} 页</span>
          <button disabled={(page === 'fixtures' ? listed : page === 'archive' ? (replayMode ? replays.length : archive.length) : jobs.length) < 50}
            onClick={() => { setOffset(offset + 50); setSelected([]); }}>下一页</button></div>}
        </>}
      </section>}
    </main>
    {review && <dialog open className="overlay"><form onSubmit={event => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      void action(async () => {
        await request('/lottery/review', 'POST', {
          source: review.source, external_key: review.external_key,
          match_id: form.get('match') || null, reason: form.get('reason'),
        });
        setReview(undefined); await refresh();
      });
    }}>
      <h2>赛事关联复核</h2><p>{review.body.home} · {review.body.away}</p>
      <label>全球赛事 ID<input name="match" defaultValue={review.match_id ?? ''} list="candidates"
        placeholder="留空以撤销关联" /></label>
      <datalist id="candidates">{review.candidates.map(id => <option key={id} value={id}/>)}</datalist>
      <label>审核依据<input name="reason" required minLength={5} maxLength={300}/></label>
      <div className="toolbar"><button type="button" onClick={() => setReview(undefined)}>关闭</button>
        <button className="primary" disabled={busy}>保存审核</button></div>
    </form></dialog>}
  </div>;
}

function ReportView({ report, date, close }: { report: Report; date: (v: string | null) => string; close: () => void }) {
  const [family, setFamily] = useState<Model>('B1');
  const [evidence, setEvidence] = useState<Evidence>();
  const data = report.body;
  function show(item: Claim, index: number) {
    const refs = item.evidence_refs ?? (item.evidence_id ? [item.evidence_id] : []);
    const reference = (ref: string, counter: boolean, offset: number) => {
      const source = data.evidence.find(row => row.id === ref);
      return source && <button key={ref} className="text-button" onClick={() => setEvidence(source)}>
        {counter ? '查看反证' : '查看证据'}{offset === 0 ? '' : ` ${offset + 1}`}
      </button>;
    };
    if (item.statement) return <li key={index}>
      <Pill value={item.kind}/> <strong>{item.statement}</strong>
      {item.rationale && <p>{item.rationale}</p>}
      {item.direction && <small>分析方向 {display(item.direction)} · 定性置信 {display(item.confidence)}</small>}
      {!!item.missing_fields?.length && <small>缺失信息 {item.missing_fields.map(display).join('、')}</small>}
      <div>{refs.map((ref, i) => reference(ref, false, i))}
        {item.counter_evidence_refs?.map((ref, i) => reference(ref, true, i))}</div>
    </li>;
    const source = data.evidence.find(row => row.id === item.evidence_id);
    return <li key={index}><Pill value={item.kind}/> {source ? <>
      {display(item.team)} · {display(item.factor)} · {Object.entries(source.values)
        .map(([key, val]) => `${display(key)} ${display(String(val))}`).join(' · ')}
      {reference(source.id, false, 0)}
    </> : '未取得可引用证据'}</li>;
  }
  return <article>
    <button className="text-button" onClick={close}>← 返回列表</button>
    <h1>{data.teams.join(' · ')}</h1>
    <p>{data.competition} · {date(data.kickoff)} · <Pill value={report.namespace}/> <Pill value={data.status}/></p>
    <p>{data.lottery.length ? data.lottery.map(row => row.official_number).join('、') : '竞彩开售身份未确认'}
      {' · '}预测时点 {date(report.cutoff)} · 冻结 {date(report.created_at)}</p>
    <div className="section-tools"><h2>统计预测</h2><div className="tabs">
      {(['B0', 'B1', 'B2'] as Model[]).map(value => <button aria-pressed={family === value}
        key={value} onClick={() => setFamily(value)}>{value}</button>)}</div></div>
    <p>B1 是探索参考。各模型概率由统计引擎独立冻结。</p>
    <Probability baseline={data.predictions[family]}/>
    <h2>AI 研究</h2>
    {['FORM', 'SQUAD', 'TACTICS', 'SYNTHESIS'].map(node => <section className="research" key={node}>
      <h3>{display(node)}</h3>
      {data.claims.some(item => item.node === node) ? <ul>{data.claims.filter(item => item.node === node).map(show)}</ul>
        : <p>暂无该项研究记录</p>}</section>)}
    <h3>市场信息</h3>
    {data.market.length ? data.market.map(row => <p key={row.id}>
      {row.source} · {date(row.observed_at)} · {row.body.play} · {row.body.unit}
      {row.body.handicap === null ? '' : ` · ${row.body.handicap}`} · {row.body.complete ? '选项完整' : '选项不完整'}
      {' · '}{Object.entries(row.body.options).map(([k, v]) => `${k} ${v}`).join(' · ')}
    </p>) : <p>未取得合格市场截面。</p>}
    {data.limitations.length > 0 && <p>{data.limitations.join(' · ')}</p>}
    <details><summary>报告完整性</summary><code>{report.sha256}</code></details>
    {evidence && <dialog open className="overlay"><section>
      <h2>证据详情</h2><p>{display(evidence.factor)} · {evidence.source}</p>
      <p>{Object.entries(evidence.values).map(([key, value]) =>
        `${display(key)} ${display(String(value))}`).join(' · ')}</p>
      <dl><dt>观察时间</dt><dd>{date(evidence.observed_at)}</dd><dt>可用时间</dt><dd>{date(evidence.available_at)}</dd>
      <dt>发布时间</dt><dd>{date(evidence.published_at)}</dd><dt>引用标识</dt><dd>{evidence.id}</dd>
      {evidence.player && <><dt>球员实体</dt><dd>{evidence.player}</dd></>}</dl>
      <button onClick={() => setEvidence(undefined)}>关闭证据</button>
    </section></dialog>}
  </article>;
}

function Probability({ baseline }: { baseline: Baseline }) {
  const d = baseline.distribution;
  const visible = 7;
  return <>
    <div className="metrics">{['主胜', '平局', '客胜'].map((label, index) => <div key={label}>
      <small>{label}</small><strong>{percent(d.derived.wdl_home_draw_away[index])}</strong></div>)}
      <div><small>进球期望（主 · 客）</small><strong>{d.home_rate.toFixed(2)} · {d.away_rate.toFixed(2)}</strong></div></div>
    <p>有效模型 {baseline.effective_family}
      {baseline.observations === undefined ? '' : ` · 训练样本 ${baseline.observations}`}
      {baseline.fallback ? ` · 降级 ${baseline.fallback}` : ''}{baseline.cold_start ? ' · 冷启动' : ''}</p>
    <div className="split"><div className="table-wrap">
      <table className="heat" aria-label="比分概率热图"><thead><tr><th>主 \ 客</th>
        {d.grid.slice(0, visible).map((_, i) => <th key={i}>{i}</th>)}</tr></thead>
        <tbody>{d.grid.slice(0, visible).map((row, h) => <tr key={h}><th>{h}</th>
          {row.slice(0, visible).map((p, a) => <td key={a} data-probability={p}
            style={{ background: `rgba(13,113,85,${Math.min(p * 4, .6)})` }}>{percent(p)}</td>)}</tr>)}</tbody></table></div>
      <section><h3>比分概率 Top {d.derived.top_scores.length}</h3>
        <ol>{d.derived.top_scores.map(([h, a, p]) => <li key={`${h}:${a}`}>{h}–{a} · {percent(p)}</li>)}</ol>
        <p>Top 5 以外 {percent(d.derived.other_scores["5"])}</p>
        <p>完整概率网格外的尾部 {d.tail_mass.toExponential(3)}</p>
      </section></div>
    <details><summary>总进球、完整概率及版本</summary>
      <p>总进球 {d.derived.total_goals.slice(0, 10).map((value, goals) =>
        `${goals} 球 ${percent(value)}`).join(' · ')}。</p>
      <pre>{JSON.stringify(d.derived, null, 2)}</pre><p>{d.tail_rule}</p>
      <p>分布 SHA-256 <code>{baseline.distribution_sha256}</code></p>
      <p>参数 SHA-256 <code>{baseline.parameters_sha256}</code></p>
      <p>预测标识 <code>{baseline.prediction_id}</code></p><pre>{JSON.stringify(d.grid)}</pre></details>
  </>;
}

createRoot(document.getElementById('root')!).render(<App />);
