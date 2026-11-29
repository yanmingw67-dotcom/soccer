# 足球概率预测与持续学习系统 — 开发总纲 V1.0

> 面向 Codex 的工程实施与验收基线。项目暂定名 Football Research Agent（FRA）。本文件为拟定设计，未经真实数据及压力测试验证。每阶段独立开发、提交、审查和放行；未经批准不得跨阶段。目标是提高足球赛果及比分概率预测质量，不承诺准确率持续增长或盈利。

## 1. 项目目标与边界

### 1.1 核心目标

构建一个可长期运行、可追溯、可回测、可持续改进的足球研究系统。针对已知开赛时间的比赛，在赛前时点生成胜平负、主客队进球期望、精确比分概率分布及证据化分析；赛后自动补全结果、计算误差、复盘判断、提出候选规律，并通过严格的时间序列验证决定是否更新模型或规则。

系统必须在无 LLM 时保留基础预测、数据管理、评分与回测能力。引入 LLM 的增量价值必须通过独立实验证明。所有概率以真实发生频率与适当评分规则为验证依据，不使用其他专家推荐作为预测输入。

### 1.2 V1 范围与默认假设

- 单用户研究系统；中文 Web 界面；服务器单机 4 vCPU / 8 GiB RAM / 200 GB SSD，Linux x86_64；外部 LLM API，无 GPU。
- 首批历史验证建议英超、西甲、意甲、德甲、法甲，初步目标各连续至少 5 个完整赛季（仅在数据许可及可用性确认后），随后扩展。升级、降级、新球队及中立场必须处理。
- 只研究常规 90 分钟加补时比分；加时、点球大战不计入。延期、取消、中止、判罚结果等单独标记，未符合结算规则不参与评分。
- 研究预测与实际比赛的关联以稳定内部 match_id 为基础；未开赛、赛前数据时点、联赛覆盖可配置。每日北京时间 20:30 执行批量研究为默认候选计划，赛前预测快照与赛后复盘独立运行；支持手动执行。
- 如后续接入中国体育彩票竞彩足球，另设适配器验证在售状态、赛事编号、截止时间与奖金快照。无法核实时不宣称在售，且不阻断普通赛事研究。V1 不实现自动投注、资金管理、外部账号操作。
- 真实数据覆盖、实时供应商、API 凭据、预算上限待用户明确；不允许 Codex 自行购买数据、申请付费服务或上传隐私数据。模拟数据仅用于测试且明确标识。

## 2. 设计原则（强制）

1. 数据先于 Agent，统计模型先于自然语言解释。所有预测必须由概率引擎生成，LLM 不得直接编造概率。
2. 赛前预测不可篡改；修订创建新版本并保留原记录，赛后评分固定使用预先选定的预测时点与版本。
3. Point-in-time（PIT）：事件发生时间不等同于可知时间。输入必须有 available_at / observed_at，使用时要求 available_at <= prediction_cutoff；缺乏历史可知时间的字段默认不可进入回测。
4. 先验模型与市场基准严格分开；没有同一预测时点的历史市场快照时，不使用收盘数据冒充此前可见数据。不从模型训练或复盘数据向评估集泄漏信息。
5. 区分事实、推断、未知；来源可追溯，缺失数据不得伪造，置信度不是 LLM 自报的可靠性证明。
6. 模型实验与生产隔离。候选模型或规则即使历史表现良好，也必须经冻结评估与前瞻影子测试，不可由 Agent 自行发布。禁止 Agent 修改应用源码、系统提示、生产权重、调度配置或运行任意 shell。
7. 所有任务幂等、可重试、可恢复、具有限时和预算；工具采用白名单与结构化 Schema，外部文本视为不可信数据，禁止执行其中的指令。
8. 不将空白、0 条数据、全部跳过或 mock 测试当成真实业务验收通过。

## 3. 系统架构与技术选型

采用模块化单体，而不是初期微服务。Docker Compose 单机部署。

```
React + TypeScript Web UI
           │
FastAPI REST API / CLI / scheduler (Asia/Shanghai)
           │
任务工作流：确定性节点 + LangGraph（P3 接入）
  ├─ 数据适配器 / PIT 特征与证据服务
  ├─ 概率模型 / 预测服务 / 赛后评分
  ├─ 赛前研究 Agent / 复盘 Agent / 规律研究 Agent
  └─ 回测与实验验证 / 版本审批与回滚
           │
PostgreSQL + 原始数据文件/Parquet + 模型产物目录
           │
外部数据源、外部 LLM API（配置化）
```

- Python 3.12（若依赖不兼容，由 Codex 提出证据并申请调整）、FastAPI、Pydantic、SQLAlchemy、Alembic、PostgreSQL；NumPy/SciPy、Polars 或 Pandas、scikit-learn；LightGBM 后续可选。依赖用锁文件固定可重现版本，禁止猜测 SDK 接口。
- 前端 React + TypeScript + Vite。Web UI P3 建设，早期 CLI/API 验收即可。
- LangGraph 负责有状态编排与检查点；Deep Agents 仅用于 P4 复杂研究任务的可选 Harness，必须通过统一 ResearchAgent 接口接入。P1/P2 禁止为使用框架而引入框架。
- APScheduler 或轻量数据库任务队列，独立单实例 scheduler，数据库租约/唯一键保障任务不重入；初期无需 Redis、Kubernetes、独立向量数据库。规则检索首先用 SQL，语义检索必要时再用 pgvector。
- LLMProvider 接口提供结构化输出、超时、重试、Token 记账、预算、模型标识及 prompt_version；至少有 FakeProvider（离线测试）与一个可配置真实 API Provider。不得硬编码密钥。原始数据与证据持久化不依赖 Harness。
- Docker 服务：api、worker/scheduler（可按进程拆分）、postgres、web（可选）；任务并发初始 2 个 LLM 请求、1 个训练/回测进程，限制 BLAS 线程，资源实际压测后调整。

## 4. 数据架构

### 4.1 数据源与数据分层

历史赛果候选源：Football-Data.co.uk（历史 CSV，先核验字段、覆盖与使用条件）。深度事件候选源：StatsBomb/Hudl Open Data（有限比赛和赛季，核验许可/署名要求）。实时赛程、阵容、xG、伤停等使用可配置合法数据供应商，尚未指定。正式对外使用或再分发前核验许可；不绕过登录、付费、验证码或访问限制。

RAW：原始文件/响应，记录来源 URI、抓取时刻、响应校验值 SHA-256、解析版本、许可状态；STANDARD：统一球队、联赛、比赛、时区、状态及事件；FEATURE：严格按截止时间生成可重现特征；OUTPUT：预测、模型、评分与实验、规律。

所有时间数据库统一 UTC，界面显示北京时间。赛果与证据更新使用追加或修订记录，保留原始快照。历史文件若没有准确可知时间，不人为伪造抓取历史；历史完赛赛果可按已记录或保守定义的可用时间建模，声明该假设并避免同日并发泄漏；当前比赛的赛后字段绝不进入赛前特征。

### 4.2 核心表（可细化，不得丢失语义）

| 表 | 核心字段 / 用途 |
|---|---|
| data_sources | id, name, terms_status, coverage, enabled |
| raw_artifacts | id, source_id, uri, fetched_at, sha256, path, parser_version |
| competitions, seasons, teams, team_aliases | canonical ID, source mapping, valid_from/to, status；别名冲突进入审核 |
| matches, match_revisions | match_id, competition, season, home/away_id, kickoff_utc, venue, status, observed_at；保留改期 |
| match_results | match_id, goals_home/away_90, status, available_at, source_ref, revision |
| match_observations | match_id/team_id, feature_name, value, unit, event_at, available_at, source_ref, quality, revision |
| feature_snapshots | match_id, cutoff, schema_version, feature_hash, values, missing_mask, input_refs |
| models / model_versions | family, version, config, artifact_hash, training_window, trained_at, feature_schema, status |
| predictions | run_id, match_id, cutoff, model_version, snapshot_id, score_dist, expected_goals, wdl_probs, status, created_at, immutable_hash |
| research_runs / research_claims | evidence_refs, model/prompt_version, factor, direction, confidence, fact/inference/unknown, uncertainty, structured output |
| evaluations | prediction_id, result_revision_id, score_log_loss, wdl_log_loss, brier, exact_hit, top_k_hit, goals_error, evaluated_at |
| reviews | prediction_id, result_ref, pregame_claim_refs, postgame_evidence, error_category, confidence, status |
| rules / rule_versions | testable hypothesis, formal condition, target, scope, feature dependencies, min_sample, experiment_id, lifecycle_status, evidence |
| experiments / experiment_runs | baseline/candidate versions, manifest, folds, metric, uncertainty, cohort, data_hash, code_commit, status |
| release_events | action, old/new version, actor, reason, timestamp, approval_ref |
| jobs / job_attempts | task_type, idempotency_key, state, lease, retry_count, error_code, cost, created_at |

必须具备唯一键、外键、必要索引（match_id+cutoff，team_id+available_at，job unique key）、数据迁移和校验。预测不可覆盖由 DB 层或等效强约束实现，不仅靠前端禁用。生产活动版本以事务化指针管理；赛后结果修订触发新评价版本，不静默覆盖。

## 5. 统计预测引擎

### 5.1 P2 必须实现的三个基线

B0：联赛历史主客平均进球率的独立 Poisson，使用截止时间之前的历史数据。B1：动态攻防强度 Poisson，含主场优势、联赛截距、正则化与时间衰减。B2：Dixon–Coles 候选模型，在 B1 基础上处理低比分相关性，参数拟合必须可重现，检查概率非负及收敛性。B2 不保证优于 B1；验证不通过仍保留 B1。冷启动球队使用联赛先验或明确的层级收缩，标记低覆盖，不以未知值 0 代替真实能力。

以模型计算主客进球期望 λh、λa，动态生成比分概率网格。尾部不能丢弃：扩展矩阵至遗漏概率低于 1e-10 或有严谨尾部表示；实际极端比分评分按模型真实 PMF 而非伪造截断值，明确数值保护。胜平负、总进球、BTTS 等均从同一联合分布计算；展示 Top 3/5 比分、其他比分概率及尾部。不能独立生成相互矛盾的概率。

### 5.2 后续模型增量

- 特征：分主客场滚动攻防、对手强度调整、休息天数、赛程密集、联赛/赛季、阵容可用性、球队战术数据、比赛目标；xG 等仅在历史时点覆盖可核实时启用。
- 从训练数据估计特征对 log λh / log λa 或联合概率分布的影响，禁止随意指定固定百分比叠加。记录缺失掩码、正则化、交互项、特征消融，防止重复计量。
- LLM 输出候选语义因子，例如高位防线 vs 快速反击、关键组织者缺阵、领先后控球/降速倾向。先生成结构化特征与证据，再以独立数据学习影响；未经验证的因子仅用于解释，不改生产概率。
- P4/P5 可选建立 LightGBM 等候选模型、情景混合模型（先入球、领先/落后状态的行为），必须先明确可获得的事件数据、预测时点和评估计划，不用赛后状态当赛前特征。
- 市场隐含概率（同一时点且来源合规）仅作为独立对照或明确标识的候选特征。去除超额概率的方法固定，赔率缺失不伪造，禁止以收盘数据对早期模型做不公平比较。

## 6. Agent 工作流设计

### 6.1 赛前预测（P3）

发现赛事 → 数据采集及质量门禁 → 固定截止时间并构建 feature_snapshot → 运行生产统计模型 → 并行研究（实力/状态、阵容、战术/目标；市场可选）→ 汇总可核验事实和推断 → 校验证据 → 产生研究报告 → 原子提交预测与状态。预测时间不得晚于开赛。失败或覆盖不足时输出降级基线或明确 SKIPPED，不以生成式推测填空。

研究节点输出结构化 JSON：match_id, cutoff, factor_key, fact/inference/unknown, evidence_refs, observed_at, direction, confidence_level, missing_fields, rationale。证据 ID 必须存在且截止时间合格；引用错误、输出 schema 错误有限重试，仍失败则降级。LLM 不得直接调用模型发布或训练写权限。

P3 初期仅三个实际研究节点，不为每个概念独立创建 Agent 进程；统一模型 API 与上下文压缩，按需扩展。综合节点整理概率、解释和主要未知项，不重写统计概率。报告有事实来源和时间，输出中文。

### 6.2 赛后复盘（P4）

拉取官方/授权结果 → 匹配赛前快照 → 计算评分 → 在不知道复盘结论之前固定模型评分 → 核验比赛过程（若有数据）→ 对比赛前具体主张 → 分类：实力偏差/战术/阵容/状态/战意/比赛进程/突发事件/数据质量/概率过度自信/无法归因。

结果错不等于逻辑错；过程判断对不等于概率准确。复盘输出 supported / contradicted / insufficient_evidence，对缺失比赛过程的数据不得编造红牌、进球原因等。复盘结论只进入研究库，不直接修改预测模型。

### 6.3 规律研究（P4/P5）

每日归因样本 → 周期聚合 → 发现候选假设 → 结构化为可执行条件与可检验目标 → 定义最小样本及预注册指标 → 用开发集训练/筛选 → 独立验证 → 影子运行 → 审批发布或拒绝 → 持续监控及回滚。

规则状态：DRAFT → PROPOSED → BACKTESTED → SHADOW → APPROVED → ACTIVE，或 REJECTED/RETIRED；允许经审计回滚。禁止 LLM 将自然语言直接标为 ACTIVE。记录规则作用范围、例外、证据、训练/测试样本、时间范围、效果量及不确定性。无法转换成可测量条件则保持研究备注。

## 7. 评估与迭代：不能用命中率替代概率质量

### 7.1 数据切分和防泄漏

先划定训练期、验证期、冻结测试期；按时间滚动 expanding-window，训练、特征拟合、超参数选择、概率校准均仅使用当时可见数据。比赛按 kickoff 分组，不能用同一场或同时开赛后才出现的数据。冻结测试集不可反复调参；每个开发周期仅用于独立确认，后续以前瞻新样本或新的冻结窗口评估。所有模型在同一预测 cutoff、同一有效样本、同一结果修订上配对比较。预先登记缺失及剔除规则，报告全量覆盖率、跳过及失败数量，不能筛掉预测困难的比赛后自称提升。

### 7.2 指标

主指标：精确比分负对数似然（-log P(实际主客比分)，越低越好）。辅助：胜平负 log loss、三分类 Brier（各类平方误差之和，固定定义）、胜平负准确率、Top1/3/5 精确比分覆盖、主客进球 MAE、总进球误差、校准分箱（含样本数）、分联赛/强弱/数据缺失场景表现、覆盖率、成本与耗时。输出实际概率而非单个比分。对数保护策略、样本口径、模型版本、评价代码版本均写入 manifest。

必须比较 B0、B1、B2/实验版本；市场基准只在可比较数据上另报。报告配对差值及按比赛周/时间块自助法置信区间（考虑依赖性；样本不足明确不确定），多个候选需控制多重比较或预先限制数量。模型不能因为某几场命中就升级。

### 7.3 建议初始发布门槛（工程策略，非已验证规律）

- 提前锁定指标和阈值。冻结样本原则上至少 1,000 场、至少 3 个非重叠时序评估窗口，且按联赛披露覆盖；不足时保持候选。不能机械用样本数替代统计功效判断。
- 候选相对生产模型的比分 log loss 改善至少 1%，配对差值的 95% 时间块 bootstrap 区间上界小于 0（candidate - incumbent）；WDL log loss 不恶化超过 1%，覆盖率不下降超过 2 个百分点，主要适用联赛不得出现预设的显著劣化。阈值需在看测试集之前批准，可在后续版本预注册调整。
- 前瞻影子运行初始至少 200 场已结束有效比赛、至少 4 周，使用真正赛前数据，比分 log loss 不劣于生产且无严重运行问题；若不确定性仍高，延长。不得因时间到期自动上线。
- 生产发布由管理员明确审批，保留模型产物和配置。出现概率非法、数据泄漏、模型异常等立即停用候选；实际长期退化触发审核/回滚而不是自动追逐近期结果。
- 对复杂战术/阵容因子可在特定场景独立验证；若只在小样本有效，只记录研究结论而不启用全局规则。

## 8. API / UI / 任务

建议 REST 路径（允许扩展但应形成 OpenAPI）：
- GET /health/live, /health/ready；GET /api/v1/data-sources, /api/v1/data-quality
- POST /api/v1/jobs（ingest / predict / settle / review / backtest，返回 job_id）；GET /api/v1/jobs/{id}；支持取消非关键任务。
- GET /api/v1/matches（日期、联赛、状态）；GET /api/v1/matches/{id}/predictions；GET /api/v1/predictions/{id}（概率分布、证据、版本）；GET /api/v1/predictions/{id}/evaluation、/review。
- GET /api/v1/models, /api/v1/experiments, /api/v1/rules；POST /api/v1/experiments；POST /api/v1/models/{id}/approve、/activate、/rollback（权限、事务及审计）。
- 用户界面：赛事研究工作台（列表/日期/联赛/覆盖）、单场分析（概率网格、主客 xG 期望、Top比分、证据、缺失、版本和赛前时点）、历史与复盘、预测质量看板（样本口径/概率校准/各联赛）、规律与实验、数据源和任务、模型版本管理。显示模型的 expected goals 与第三方实际 xG 数据不同，勿混淆。
- 默认手动任务、定时任务都经统一 job service。每日研究 20:30（北京时间），赛后每 2 小时尝试同步可用结果，周度研究候选规则、月度回测任务可配置；未满足样本门槛时只报告，无强制发布。单用户初期可用本地账户/反向代理认证，生产禁止裸露管理端，TLS、访问控制、审计、密钥环境变量、敏感字段日志脱敏、数据库不映射公网端口。

## 9. 分阶段开发与验收

验收状态 PASS / FAIL / BLOCKED / NOT_RUN / NOT_APPLICABLE（需理由）。真实外部数据和真实模型调用分别验收，不得用 fake 冒充。每阶段验收包包含：Git commit、变更清单、执行命令、环境版本、测试输出、实际数据数量/来源/截止时间、日志或截图、风险与限制、需求-测试映射。未授权凭据或数据缺失标 BLOCKED；核心门禁 BLOCKED 时不宣布该阶段完整通过。开发者不得修改验收标准来适配结果。

### P0 工程初始化与契约（本次唯一授权的开发阶段）

范围：新独立仓库；目录结构、依赖锁、Docker Compose、PostgreSQL 迁移最小骨架、FastAPI /health/live 与 /health/ready、配置和日志、测试与文档、PIT 时间及数据规范、阶段验收模板。禁止实现真实数据抓取、预测模型、Agent 或 UI 业务页面。

验收：
- P0-01 仓库目录、README、AGENTS.md、docs/architecture.md、docs/data-contract.md、docs/acceptance.md、docs/decisions/ADR-001.md；保留总纲。
- P0-02 依赖可锁定，使用环境变量配置，无真实密钥提交；.env.example；Compose 不暴露 PostgreSQL 公网端口。
- P0-03 空数据库可执行迁移至 head；健康接口连接数据库后为 ready，数据库不可用时返回 503；不以 mock 代替 PostgreSQL 集成测试。
- P0-04 unit tests 与 integration tests 独立；CI 执行 lint/typecheck（约定范围）/pytest；提供不依赖外网、真实 LLM 或数据的测试路径（已安装依赖情况下）。
- P0-05 容器正常启动及重启；文档含启动、测试、停止、数据持久化说明、UTC/北京时间规范和资源预算；若本机无 Docker/PostgreSQL，相关项目 BLOCKED 并报告，不造假。
- P0-06 阶段报告 reports/P0_ACCEPTANCE.md 和实际命令输出；停止，不进入 P1。

### P1 历史数据底座

实现合法真实 CSV 导入、RAW/STANDARD 分层、标准 ID、球队别名、时区、状态、结果、导入重跑、质量报告及 PIT 特征接口。可离线导入用户提供的真实历史文件；数据源许可未明确时只提供适配器，不擅自获取。

验收：P1-01 最少一个联赛、两个完整连续赛季的真实可用数据验证，目标扩展到五联赛五赛季；披露实际覆盖与缺失。P1-02 同一文件重复导入行数不增加；同名球队歧义不能静默合并。P1-03 日期、比分、状态、主客队、时区、原始哈希可追溯。P1-04 模拟改期、重复、错别名、缺失字段、时间边界，全部按规则处理。P1-05 人工抽查至少 30 条与原源一致（包括边界样本）。P1-06 人造未来字段必须被 PIT 门禁拒绝；测试数据标识隔离。P1-07 提交数据质量报告及 P1 验收包。

### P2 统计基线与滚动回测

实现 B0/B1/B2、训练/预测 CLI、不可变预测快照、比分分布、评分、滚动验证及模型版本。暂不接入 LLM。若数据规模尚不足以满足完整冻结测试门槛，报告有限验证结果，禁止宣称模型优胜。

验收：P2-01 已知 λ 的解析概率测试、低比分修正合法性、尾部、极端比分、零概率防护。P2-02 所有概率非负且总和误差 <=1e-8（含尾部），各市场派生概率一致。P2-03 冷启动、模型不收敛、缺失数据降级明确。P2-04 人造泄漏（同场赛后数据、未来数据、全局标准化、未来标签）自动测试拒绝。P2-05 至少真实 3 个滚动窗口（数据不足 BLOCKED），每个窗口报告样本数、时间段、B0/B1/B2 实测指标及配对结果；任何模型不被强制认为更优。P2-06 同一数据/配置/随机种子复现结果（约定浮点容差）。P2-07 DB 不允许改写已发布预测；回测产物、模型版本、结果完整可追溯。

### P3 赛前 Agent 与运行工作台

接入 LangGraph、统一 ResearchAgent/LLMProvider、赛前结构化研究、真实未来赛程数据适配、预算/超时/重试/检查点、任务接口、中文 UI 基础页面。禁止自动把未经验证的 LLM 因子纳入正式概率。

验收：P3-01 FakeProvider 端到端通过；有授权真实 API 时验证至少 10 场真实赛前比赛（不足或未授权 BLOCKED），报告 Token、证据覆盖、延迟及失败。P3-02 提示注入、伪造引用、无时间证据、未来证据、结构错误、LLM 超时均拒绝或降级。P3-03 同一 job 重复执行不产生重复发布；进程中断可恢复；数据库不可用时安全失败。P3-04 对比 LLM 开/关基础统计概率一致；UI 与 API/DB 数值相符并可查看证据。P3-05 任务队列有界，单机压测在 P5 完成；单场/批量不可越过 cutoff。P3-06 实时源未配置不冒充真实运行。

### P4 复盘、规律库及实验闭环

实现自动结算与分版本评分、研究主张复盘、候选规律结构化、实验清单和回测、可选 Deep Agents 研究工作流。不能依靠 Agent 自评决定模型升级。

验收：P4-01 真实历史预测或前瞻预测的结算可重放，延期和结果修订正确；至少 30 场真实赛果复盘的评价/来源可核验，历史复盘必须区分回测生成与真实前瞻预测。P4-02 命中但过程有误、未命中但逻辑合理、缺失事件证据等测试能区分。P4-03 候选规则可执行、可证伪、不可直接 ACTIVE。P4-04 实验 manifest、冻结评估门禁、失败候选保留、LLM 无发布权限。P4-05 新增真实验证样本和规则效果量；若无足够数据只能留在候选阶段。P4-06 每日/周/月任务独立、失败重试及审计；不重复创建结果。

### P5 模型持续竞争、发布与生产部署

实现实验/影子评估与发布管理、运行监控、备份恢复、部署说明；可选择一个经可测量数据支持的候选因子或模型，不要求在 V1 验收时证明盈利或必然胜过基线。

验收：P5-01 模拟优胜/失败/样本不足候选，只有满足预注册条件且审批后可发布；真实候选未达门槛继续影子运行。P5-02 回滚恢复旧模型和配置，不修改历史预测；备份在独立数据库恢复并核验关键数据。P5-03 4C8G 或等效环境真实压测，记录数据量、CPU/RSS、磁盘、错误率、p95 延迟、训练回测时长；初始目标：200 场/日研究队列限流（外部 API 耗时另报）、10 万历史赛果量级可管理、单机峰值 RSS <=7 GiB、无 OOM，健康及普通查询不中断。具体耗时 SLA 等 P2 实测后冻结。未取得目标机器则 BLOCKED，不以本地模拟代替。P5-04 权限、密钥、网络、日志、安全扫描、预算配置及断网降级。P5-05 部署/升级/回滚/备份 SOP、运维看板、最终验收矩阵，逐项 PASS/FAIL/BLOCKED。最终生产候选仍需实际前瞻样本满足门槛。

## 10. 建议仓库结构

```
football-research-agent/
  AGENTS.md                 # 开发约束与阶段门禁
  README.md
  pyproject.toml / lockfile
  .env.example
  compose.yaml
  docs/
    development-plan.md
    architecture.md
    data-contract.md
    acceptance.md
    decisions/
  backend/
    app/
      api/ config/ db/ jobs/
      ingest/ features/ modeling/ prediction/
      agents/ evaluation/ review/ experiments/ registry/
    migrations/
  frontend/                 # P3 起
  tests/unit/ tests/integration/ tests/fixtures/
  scripts/
  reports/                  # 各阶段验收报告，不提交密钥及大数据
  data/ models/             # Git ignore，运行时持久化
```

## 11. Codex 协作与验收纪律

用户为需求决策者和发布审批人；ChatGPT 提供总体方案、阶段任务书、验收用例、独立审查与整改指令；Codex 负责代码、测试、报告和修复。ChatGPT 需收到仓库链接（具有授权访问）或代码/差异与实际测试材料后才可验收；不能把 Codex 自述当成独立通过。每阶段提交一次明确 Git commit；禁止将足球项目混入其他现有项目。若无法独立复跑，标记仅审阅或 BLOCKED，不能声称已执行。

验收报告固定格式：阶段/commit/环境/执行时间；验收 ID、要求、实际执行命令、结果证据、PASS/FAIL/BLOCKED/NOT_RUN、备注；测试总数及跳过原因；数据及模型真实/模拟标识；未解决问题及复现步骤；资源记录；下一阶段建议（不等于授权）。发现严重问题先修复，复测后再申请下一阶段。

## 12. 资源与外部依赖

建议 Ubuntu 24.04 LTS、4C8G、200GB SSD、5Mbps 公网（主要 API/结构化数据，按实际吞吐调整），无 GPU。使用容器内存限制、单训练任务、低并发 LLM、日志轮转、每日备份至独立位置。若部署地访问外部数据和模型 API 不稳定，先验证合规网络连通性，不假设服务器可直连；无法访问时保留离线导入与外部 Provider 配置。

粗略内存预算：OS/容器 1GiB、数据库 1.5GiB、API/前端 0.5GiB、Agent/worker 1GiB、采集/调度 0.5GiB、训练/回测 2.5GiB、余量 1GiB。资源仅规划，实际以 P5 压测为准。成本主要取决于数据许可和大模型用量；P3 实测每场 Token 后制定日限额及月预算，不设未经验证的金额。

## 13. 参考资料与待确认事项

- LangGraph: https://docs.langchain.com/oss/python/langgraph/overview
- Deep Agents: https://www.langchain.com/deep-agents
- 历史比赛数据候选: https://football-data.co.uk/data.php
- StatsBomb/Hudl Open Data: https://github.com/statsbomb/open-data
- 上述链接用于候选技术与数据源调研，不代表已经获得所有数据的授权、历史时点证明或覆盖。
- 当前待确认：独立 Git 仓库地址、可用历史/实时数据提供方式及许可、LLM API 与额度、目标服务器。P0 无须真实凭据或真实数据即可推进；P1 后逐步解决。
