# FRA P3-LIVE 联调验收记录

免费试点在独立 REAL 数据库冻结了 34 份原始统计报告，赛季完赛回补后另冻结 34 份重算报告。首次 DeepSeek 调用以 `CALL_FAILED` 独立保留。重新录入凭据后，官方模型列表和单场真实请求均返回 HTTP 200，赛前报告冻结为 `PARTIALLY_COMPLETE`。P3 整体仍为 BLOCKED，完整 Agent 0／10。[DeepSeek 单场真实赛前复验](P3_LIVE_DEEPSEEK_RETEST.md) · [真实 Agent 联调与赛季回补](P3_LIVE_AGENT_CONTINUATION.md) · [免费真实数据试点](P3_LIVE_FREE_PILOT.md)

本轮离线优化四节点的提示、证据校验和脱敏修复。三场真实复验等待新的项目授权。[分析质量优化](P3_LIVE_AGENT_QUALITY.md) · [三场审批申请](P3_LIVE_AGENT_QUALITY_APPROVAL.md)

## 历史工程验收基线

**P3 整体保持 BLOCKED，真实完整前瞻 0/10。** 后续工程基线是已独立复验的 `d7dc4636881e1cbdcd4827a95e45656a75c79bed`，基线 133 项测试均通过。北京时间 2026-11-30 已用合成响应验证原生源与 DeepSeek Flash 接入。两家数据 API、DeepSeek 和竞彩的真实请求均为 0。实际开售分母、匹配率、Provider 用量、延迟和账单仍无观测。

| 编号 | 状态 | 当前证据及待完成项 |
| --- | --- | --- |
| L01 | 工程 TEST 通过，REAL BLOCKED | Football-Data.org v4 接赛程／常规比分、积分榜。API-Football v3 接赛程／常规比分、排名、首发和伤停。原生鉴权、固定路由、包结构、配额、PIT、证据准入及原始摘要已测试。待书面使用授权、获批 Key 和实际联赛赛季覆盖。 |
| L02 | 工程 TEST 通过，REAL BLOCKED | `deepseek-flash` 支持 `max_tokens`、JSON、两种思考模式、结束原因、超时、用量和最坏费用预留。待批准请求、数据外送、会话和费用上限，再采集真实调用与费用差异。 |
| L03 | 工程 TEST 通过，REAL BLOCKED | 合成原生赛程已通过正式 PostgreSQL 入库。已验证可信完赛上界去重、来源预算、PIT 和普通赛事冻结。待真实身份映射、获批取数、正式入库、新鲜度和真实因子。 |
| L04 | BLOCKED | 普通赛事可按比赛 ID 提交。合成 TEST 项在无任何竞彩记录时冻结 `COMPLETE` 报告，含已核验的 FORM、SQUAD、TACTICS 推断和综合结论。真实尝试、完整、降级、失败和拒绝均为 0。 |
| C01、C02 | BLOCKED | 竞彩授权和开售真值、身份关联及逐场独立对照单独验收。普通真实研究不依赖这两项。 |
| L05 | BLOCKED | 已提交源码、脱敏配置、回归与空实测账本；真实 10 场报告、对账、实际开球和逐项采集审计仍待。 |

[配置与操作](../docs/p3-live-configuration.md) · [数据源权限与覆盖](P3_LIVE_SOURCE_AUTHORIZATION.md) · [REAL 机器可读审计](p3-live-audit/real-status.json) · [P3-R1 工程证据](P3_R1_ACCEPTANCE.md)

## 项目负责人审批单

| 事项 | 请批准或提供 | 申请入口及成本 | 用途 |
| --- | --- | --- | --- |
| A1 中国竞彩足球 | 批准由项目方转询授权，或提供已依法取得且可供本项目使用的源文件。取得接口或交付格式、凭据方式、刷新频率、SLA、样本与书面报价。逐项批示自动读取、存储期限、内部研究、报告及有限模型外送；提供授权引用、允许赛季及执行人。 | 官方 `tcservice@sporttery.cn`／95086。未公布数据套餐、免费配额或价格。此项先询权与报价，采购需按报价单另批。 | 识别并核验官方真实开售、市场版本与正式开奖，保留未匹配记录。 |
| A2 全球赛程及比分 | 批准 Football-Data.org Free 试联调，先从已知具双循环常规赛的英超等赛事中核对赛季和球队。确认许可引用、署名、存储会话及停订条款条件。核验 Free 赛程和比分延迟后，如需深度信息或更广覆盖，再提交付费申请。 | [注册入口](https://www.football-data.org/client/register)。€0/月、10 次/分钟。公开升级报价为 Free + Deep Data €29/月、Standard €49/月，税按适用条件另计。 | 获取未来开球、赛事改期、积分榜和常规时间完赛比分，接到 P1 正式契约。 |
| A3 赛前因子 | 批准 API-Football Free 验证获准联赛赛季，取得内部留存、研究、报告及外送适用的权利确认。明确字段白名单。若免费赛季或额度不足，再批控制台实价。球队和联赛公告另按指定来源审批。 | [API-Football 控制台](https://dashboard.api-football.com/)。US$0/月、100 次/日。Pro 7,500 次/日，公开价 US$16/月及 US$19/月均可见，控制台结账及税费待确认。 | 阵容、伤停和积分榜证据，记录每场可用时间和缺失状态。 |
| A4 真实模型 | 确认 DeepSeek、`deepseek-flash` 与官方 Chat Completions，提交审批引用、数据外送范围、保留与训练选项、费用币种、实际单价、单次与每日成本、调用数和 Token 上限。凭据经本地机密配置注入。 | [DeepSeek API 控制台](https://platform.deepseek.com/) · [官方定价](https://api-docs.deepseek.com/quick_start/pricing/)。官方高峰美元输入缓存命中 0.006、未命中 0.30，输出 1.20／百万 Token。实际价格、额度及账单待账户核验。 | 先验证最小 JSON 请求，再用获准赛前证据联调专项分析和综合。 |

A1 官方询权入口见[竞彩网联系方式](https://www.sporttery.cn/jczx/jczq/fx/20200730/3001431.html)。项目方可明确批复 A1–A4 的用途、权限、范围、价格或零费用上限与生效日期。当前审批尚未取得，供应商付费及真实模型请求均未发起。先完成 A2、A3、A4 的批复即可验证普通赛事，A1 的竞彩专项独立推进。

A4 的预算由四个研究节点和每节点至多两次尝试确定。十场各进行一遍最多预留 80 次研究请求，另列接口探测和补选场次额度，并按北京时间计入对应的日上限。每个尝试都占用本地预留，包括可能已被上游计费的超时。选定模型后按该模型的 Token 计量规则和费率确定次级上限；若模型使用推理 Token，应将其纳入批准的输出口径。逐条记录时间窗口、节点、结果、输入和输出 Token、耗时、预留额，结合供应商请求或明细标识和账单窗口核账。记录账单成本与预留的差额及计价口径。无法对账的保留待核状态。审计中的 Token 和预算字段均可从现有 `fra.p3_attempts` 提取，供应商对账标识及账单仍需在获批账号中核验。

## 批准后的取证口径

1. 按来源登记具体权限、采集窗口和调用预算。对比原生与标准包的摘要，核验联赛、赛季、球队、正式赛程状态和赛制，保留每条未匹配、歧义、源失联、过期、杯赛及拒绝记录。真实完赛回流单独检查首次可用点、比分口径及进入其他场次历史样本的 PIT 时序。
2. 在获准的同一开售窗口冻结官方清单分母，以官方业务日和场次编号记录开售身份、销售状态及观测时间。用独立的联赛官方或已获准的第二来源核对联赛、主客队、开球及其修订。销售状态以中国竞彩网来源为准；独立赛程来源核验比赛身份。逐条保存对照结果、来源、时间、证据定位和不匹配原因。无明确独立记录或多候选时保留未匹配／待复核。比率按原窗口分母计算。
3. 在候选实际开球前通过正式入口冻结。每场以同一真实比赛 ID、截止时间、快照、B0/B1/B2 ID 与概率摘要、各专项与综合、支持和反向引用、缺失字段、真实调用与保留的用量记录、研究状态、报告冻结时刻及哈希出具审计。赛后另附可独立核验的实际开球时间；实际开球晚于冻结方可计数，计划开球与事实开球分别记录。无可核实实际开球的记录维持待验。
4. 用 `fra.p3_reports` 与 `fra.p3_proofs` 核对冻结与哈希，通过 `fra.p3_items`、`fra.p3_job_events`、`fra.p3_attempts`、`fra.p3_source_attempts` 与隔离清单覆盖全部候选和尝试。全量保留已失败、降级、取消、未匹配及不在训练覆盖范围内的样本。只累计不同比赛的 REAL 完整研究且四个节点有经验证的实际推理，报告和数据按权利范围脱敏与归档。

[现有数据包与启用流程](../docs/sources/p3-r1-integration.md)

## 本地回归

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `uv run --offline --locked pytest -q tests/unit` | 0 | 97 通过，含 74 原有、23 新增 |
| `bash scripts/verify-p1-compose.sh` | 0 | 44 项原有 PostgreSQL 测试通过，含 ACL、迁移和生命周期 |
| `bash scripts/verify-p3.sh` | 0 | 16 项 P3 PostgreSQL 通过，含 14 原有、2 新增；1 项原有 Chromium 通过，含容器隔离及停机恢复 |
| `uv run --offline --locked ruff check .` | 0 | 静态检查通过 |
| `uv run --offline --locked mypy` | 0 | 97 个源文件通过 |
| `npm --prefix frontend run build` | 0 | TypeScript 与 Vite 构建通过 |
| `bash scripts/verify-p0-volume-upgrade.sh` | 0 | P0 保留卷验证升级至 `0010_p3_native_attempts` |
| `bash scripts/verify-p2-volume-p3.sh fra-p1-real-final-postgres-1` | 0 | 独立 P2-R1 副本升级，6 组历史与冻结指纹一致 |

合计 **158 项**，含基线 133 项和新增 25 项。新增覆盖固定路由与原生鉴权、重定向拒绝、分页和错误包、积分榜和阵容／伤停映射、杯赛与未核实赛果隔离、真实 PG 的授权与额度门禁、完赛首见时点、无竞彩身份的报告冻结，以及 DeepSeek 的思考模式、截断、临时失败、超时和预算。合成请求与结果分别由本地 HTTP 桩及 TEST 数据库提供。

[数据源契约测试](../tests/unit/test_p3_native_sources.py) · [DeepSeek 契约测试](../tests/unit/test_p3_deepseek.py) · [PostgreSQL 联调](../tests/integration/test_p3_native_live.py)
