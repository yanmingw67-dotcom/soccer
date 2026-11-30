# FRA P3-R1 整改验收

受验基线为 `df2868c794b720acb238d10ff2124763cd35a08c`，整改代码提交为 `d7df5b82fd247b592998d8955a27cbe54f20f1c7`。本地证据于 2026-11-30T13:31:45+08:00 汇总。数据库迁移为 0009_p3_r1_sources。

**工程自验通过，整体验收保持 BLOCKED。** 119 项原有用例与 9 项新增用例通过，共 128 项。本地实际执行了 69 项单元、44 项原 PostgreSQL、14 项 P3 PostgreSQL 和 1 项 Chromium。真实赛前研究为 0/10。

| ID | 状态 | 观测 |
| --- | --- | --- |
| R01 | PASS | LangGraph 专项和综合节点提交结构化机制、方向和支持／反证。可信解释器复核同源事实、关系、身份和时间，生成中文结论。 |
| R02 | PASS | 真实 PG 验证外部 ID 到新赛事、重复导入、正式改期、自动关联、冻结、完赛结果准入、取消、杯赛隔离及旧报告不变。 |
| R03 | PASS | 提供球队实体、联赛赛季、PIT 历史、对手历史场均得分、时效、阵容伤停、战术、只读模型和获准市场信息。空结果降为证据不足。 |
| R04 | PASS | 多源独立健康、每源限流与额度、FULL 与 DELTA、过期和失联清单阻断。供应商授权和生产联调另列 BLOCKED。 |
| R05 | PASS | P3-R1 新增 5 项单元、4 项真实 PG 专项。现有权限、模型哈希、Provider 错误处理及浏览器重新验证。 |
| R06 | PASS | 119 项原有回归通过，新增 9 项通过。保留原总纲及证据；提交验收矩阵、截图及可核对审计。 |
| R05-01/D03 | PASS | 两个精确候选，AMBIGUOUS 且 match_id 为空。 |
| R05-02 | PASS | 以来源赛事、赛季和球队 ID 从零创建正式赛事。 |
| R05-03 | PASS | 重复包复用，改期保留同一内部赛事及不同版本。 |
| R05-04 | PASS | 正式赛果首次观测前被排除，之后可供另一比赛训练。 |
| R05-05 | PASS | 双来源独立额度、失联、陈旧包、全量缺席、未知销售状态及已排队自动研究的二次校验均测试。 |
| R05-06 | PASS | 实际 LangGraph 试运行形成近期方向、名单冲突、战术对照及替代解释；浏览器打开反证。 |
| R05-07 | PASS | 合法引用也不能支持错误事实、反向方向或不同球员的证据。非法工具和结果字段拒绝。 |
| R05-08 | PASS | 所有四个节点返回空分析时，真实 PG 冻结的研究状态为 EVIDENCE_INSUFFICIENT。 |
| R05-09 | PASS | 容器网络及 PostgreSQL 登录拒绝历史比分、RAW、评价、旧预测或未授权快照。 |
| R05-10 | PASS | 同一已准入训练快照下核对 B0、B1、B2 参数及分布哈希。 |
| PROVIDER-CONTRACT | PASS | 本地 HTTP 桩与 FakeProvider 验证授权拒绝、状态码、超时、有限重试、调用及费用预留上限、未知用量标记；计费账单仍无实测。 |
| REG119 | PASS | 原 64 单元、44 P0–P2 PostgreSQL、10 P3 PostgreSQL 与 1 浏览器用例，共 119 项。 |
| P3-01-REAL | BLOCKED | 实际真实模型调用 0 次，真实研究 0/10。 |
| C01 | BLOCKED | 竞彩授权批量获取、留存及衍生使用条件未获批。 |
| C02 | BLOCKED | 本轮无真实竞彩入库或真实逐场独立源对照。 |
| REAL01 | BLOCKED | 待真实来源、Provider 凭据、域名、模型与费用额度审批。 |

## TEST 分析与赛事证据

浏览器在 2 个 TEST 目标上冻结 3 份报告，记录 12 次 FakeProvider 调用。实际报告中的阵容主张指出，同一个球员的缺阵信息与预计首发信息相冲突。解释列出公告更新和发布口径差异，保留未知方向和待核实的首发、伤停。战术对照提出压迫与低位防守可能改变出球或反击条件。可信端复核机制前提及每条证据引用，按接纳的来源状态渲染中文陈述。原预测与评分模型逻辑保持不变。

新增赛事生命周期使用真实 PostgreSQL 和 TEST 外部赛事 ID。赛前冻结后，夹具用正式改期修订将开球移到已结束的时段，再收取完赛。首次观测时间由导入进程记录。报告、赛程、赛果及其他赛事的训练样本哈希均可复核。

[分析、证据和反证](p3-r1-audit/analysis-example.json) · [赛事生命周期](p3-r1-audit/fixture-lifecycle.json) · [D03 歧义](p3-r1-audit/ambiguity.json) · [运行记录](p3-r1-audit/test-runs.jsonl) · [首页截图](p3-r1-audit/workbench-home.png) · [报告截图](p3-r1-audit/workbench-report.png)

## 外部审批

1. 竞彩授权来源、数据格式与许可证，包括批量获取、留存、研究、外送和衍生输出。
2. 全球未来赛程、正式完赛及阵容、伤停、赛前背景来源的许可与覆盖，以及可靠的常规赛、球队和球员身份映射。
3. 真实 Provider、模型、凭据和允许域名；批准单次输出、每日 Token、调用与费用额度。费用预留是本地控制，实际费用须由供应商账单核对。

本轮无真实 Provider 调用或实际成本样本，保持 P3-01 真实子项、C01、C02 与 REAL01 为 BLOCKED。

[多数据源可执行接入方案](../docs/sources/p3-r1-integration.md)

## 执行证据

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `uv run --offline --locked ruff check .` | 0 | 静态检查通过 |
| `uv run --offline --locked mypy` | 0 | 91 个文件通过 |
| `uv run --offline --locked pytest tests/unit -q` | 0 | 69 通过（64 原有、5 新增） |
| `npm --prefix frontend run build` | 0 | TypeScript 与 Vite 构建通过 |
| `bash scripts/verify-p3.sh` | 0 | 14 项真实 PG 和 1 项 Chromium；容器隔离及 PG 停机恢复 |
| `bash scripts/verify-p1-compose.sh` | 0 | 44 项原 PostgreSQL 回归与容器生命周期 |
| `bash scripts/verify-p0-volume-upgrade.sh` | 0 | 原 P0 物理卷升级成功 |
| `bash scripts/verify-p2-volume-p3.sh fra-p1-real-final-postgres-1` | 0 | P2-R1 副本升级到 0009，六组冻结/历史指纹一致 |

本地环境为 macOS arm64、Python 3.12.14、PostgreSQL 17.12 Docker、Node 22、Playwright Chromium。在完整的新旧测试组合下验证了原模型与网络约束。报告在托管运行前冻结，分支运行结果见下列链接。

[机器可读矩阵](P3_R1_ACCEPTANCE.json) · [迁移前后指纹](p3-r1-audit/retained-fingerprints.json) · [审计文件哈希](p3-r1-audit/SHA256SUMS) · [GitHub Actions](https://github.com/yanmingw67-dotcom/soccer/actions?query=branch%3Ap3-review)
