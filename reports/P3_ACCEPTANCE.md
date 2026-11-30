# P3 本地验收

本地验收记录时间为 2026-11-30T10:14:50+08:00。分支为 p3-review，预测与评分实际代码 Commit 为 `93fb6544a635cc76ed792f51f19698e735fe4d13`。基线为 `a64cda353d7da3d3eb4bc6ee84d7e59d06ea82e9`，追加数据库迁移至 0008_p3_workbench。

**整体为 BLOCKED。** 本地执行 86 项原有自动化回归、22 项 P3 单元测试、10 项真实 PostgreSQL P3 测试、1 项浏览器集成测试。真实赛前研究为 0/10，未完成的工程场景标记 NOT_RUN。正式模型优胜验证维持 BLOCKED。

## 实测命令

| 命令 | 退出码 | 观测 |
| --- | --- | --- |
| `uv run --offline --locked ruff check .` | 0 | lint |
| `uv run --offline --locked mypy` | 0 | 85 source files |
| `uv run --offline --locked pytest tests/unit` | 0 | 64 passed = 42 original + 22 P3 |
| `npm --prefix frontend run build` | 0 | TypeScript and Vite build |
| `bash scripts/verify-p3.sh` | 0 | 10 P3 PG cases, 1 Chromium E2E, DB stop and recovery, container ACL |
| `bash scripts/verify-p1-compose.sh` | 0 | 44 original PG cases, lifecycle and P2 predictor network |
| `bash scripts/verify-p0-volume-upgrade.sh` | 0 | P0 physical cluster retained |
| `bash scripts/verify-p2-volume-p3.sh fra-p1-real-final-postgres-1` | 0 | 0007 clone to 0008, preserved six fingerprints |
| `cd reports/p2-r1-audit && shasum -a 256 -c SHA256SUMS` | 0 | 9 original shards |

## 验收矩阵

| ID | 状态 | 观测及缺口 |
| --- | --- | --- |
| P3-01 | BLOCKED | FakeProvider 的 TEST 单场、批量、节点检查点和冻结报告已验证。真实门槛 0/10。 |
| P3-02 | PASS | 验证超时、无时间证据、未来证据、非法结构和伪造引用的拒绝，以及统计降级。 |
| P3-03 | PASS | PG 并发幂等、进程 SIGKILL 后从已持久化 checkpoint 恢复、过期 lease 栅栏、实库停止后的 503 与恢复已测。 |
| P3-04 | PASS | 同一持久化准入输入下，三模型分布哈希和参数哈希一致。浏览器从真实 PG 后端读取冻结值和证据。 |
| P3-05 | PASS | PG 验证队列和 cutoff，两个 Agent 数据库连接竞争 TEST 每日调用、Token 与成本额度时只保留一份占用。 |
| P3-06 | PASS | 默认禁用、无源浏览器显示、TEST 源登记及未授权刷新拒绝均已验证。真实连接单列。 |
| C01 | BLOCKED | 多源登记与公开入口探测完成。批量使用、存储和模型研究许可待确认。 |
| C02 | BLOCKED | 真实竞彩数据 0 条，官方总体分母未知，独立逐场对照 0 条。 |
| C03 | PASS | Agent 容器网络与真实 PostgreSQL ACL 拒绝已观察。工作台、预测和 Agent 均不能写 LIVE 准入证明。 |
| D01 | PASS | 无许可源拒绝、默认 Provider 禁用及无成本批准拒绝。 |
| D02 | PASS | 同编号两个竞彩业务日期独立入库，UTC 晚间样本跨北京时间日期。 |
| D03 | NOT_RUN | 已测全角名称规范化、缺少联赛和赛季不符、杯赛隔离与开球偏差。已测人工确认、撤销和不存在的目标。实际 PG 同时出现多个精确候选的独立场景尚未执行。 |
| D04 | PASS | 开售、停售、比赛延期及恢复分开保存，版本追加。 |
| D05 | PASS | 重复输入、版本追加、恢复开售与市场修订晚到隔离均在 PG 实测。 |
| D06 | PASS | 缺发布时间的新闻剔除，预计首发标推断，后到的确认首发保持在下一时点。 |
| S01 | PASS | 原 P2-R1 目标标签隔离回归和实际数据库读取拒绝。 |
| S02 | PASS | PG 证据台账的写权限、跨目标、篡改 cutoff、跨命名空间和过期证明均实测拒绝。 |
| S03 | PASS | Agent 实际连接禁止访问历史、RAW、评价和完整快照。旧预测容器网络隔离回归通过。 |
| S04 | PASS | 评价器回读已冻结预测并拒绝伪造 metrics；REAL 评分器从数据库重建并核对候选队列。现有冻结记录已回归。 |
| S05 | PASS | 无通用工具。非法工具字段、非法枚举、编码和嵌套内容测试拒绝。 |
| S06 | PASS | 无效与未来引用、缺时证、撤销、跨场输入和未来首次观测均拒绝或剔除。 |
| A01 | PASS | 真实 PostgreSQL 上 TEST 的 FakeProvider 单场和批量运行已冻结且有节点检查点。 |
| A02 | PASS | 非法 JSON、额外字段、长度、错误分类与未入选引用被拒绝。 |
| A03 | PASS | 用 HTTP 桩和测试 Provider 核验响应码、超时、有限重试；PG 核验降级和 8 次未知用量记录。 |
| A04 | PASS | 相同准入训练包经模型端直接运行，与图完成报告的 B0/B1/B2 参数和分布哈希逐一一致。 |
| A05 | PASS | 无授权时构造真实 Provider 被拒绝，真实 HTTP 合约只以桩测试。外部调用单列 BLOCKED。 |
| J01 | PASS | 真实 PG 并发提交同键及冲突拒绝通过；同一北京时间计划的双触发仅生成一份任务。 |
| J02 | PASS | TEST 子进程持久化 checkpoint 后 SIGKILL，模拟 lease 到点后重领，复用检查点且无重复发布。 |
| J03 | PASS | 实际停止 PostgreSQL 时写任务 HTTP 503，重启后 readiness 恢复。 |
| J04 | PASS | 延期、已越截止及晚到数据在实际 PostgreSQL 测试中拒绝或剔除。 |
| J05 | PASS | 队列背压、每场调用上限、两连接的 TEST 每日配额争用和失败计数均已测。真实计费单列 BLOCKED。 |
| U01 | PASS | 默认无真实源时显示不可用和空清单。 |
| U02 | PASS | 浏览器请求真实测试后端，单场、批量、失败刷新重试、证据查看和预测档案通过。 |
| U03 | PASS | 浏览器逐模型核对热图、派生值、TopK、完整分布质量和尾部。 |
| U04 | PASS | 缺认证、错误 Origin 及客户端提交自定义指标均拒绝，TEST 服务隔离原 REAL 读路由。 |
| REG01 | PASS | 42 个原单元及 44 个原 PG 用例回归。旧卷副本升级和九个冻结审计分片校验完成。 |
| REAL01 | BLOCKED | 真实研究 0/10，实际 Provider 调用 0，来源、凭据和费用待批准。 |

测试环境包括 macOS 26.3.1 arm64、Python 3.12.14、Node 22.22.1、Docker 29.6.1、Linux PostgreSQL 容器、Vite 7.3.8 和 Playwright 1.65.1 Chromium。运行依赖锁包含 LangGraph 1.2.24、APScheduler 3.11.3。

启动多个临时项目时本机 Docker 地址池曾耗尽。验收脚本补充测试 profile 清理，最终采用顺序执行。浏览器的 PG 停机测试使用固定的临时环回端口，以核对同一后端重连。

本报告记录本地自验。报告写入时尚未推送，并未采集托管构建状态。资源报告说明采样范围及真实费用缺口；审批项汇总于真实研究报告。

[机器可读矩阵](P3_ACCEPTANCE.json) · [数据覆盖](P3_SOURCE_COVERAGE.md) · [真实研究及审批项](P3_LIVE_RESEARCH.md) · [安全](P3_SECURITY.md) · [资源](P3_RESOURCE.md) · [GitHub Actions 分支](https://github.com/yanmingw67-dotcom/soccer/actions?query=branch%3Ap3-review)
