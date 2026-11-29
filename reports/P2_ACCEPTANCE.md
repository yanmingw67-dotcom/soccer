# FRA P2 工程自验

2026-11-29（北京时间）。P2-A 至 P2-E 代码、真实数据和核验产物提交至 `p2-review`。
受验基线 `7ce436dcee4dc403ad913c59ab9b7306f9191cd7`，实际训练和评分代码
`ffc1536d2c36f0d39c02cbfd4b0444ce93049e0d`。本报告为 Codex 工程自验，ChatGPT 独立验收待执行。

P1-05 记为 `PASS_BY_APPROVED_ALTERNATIVE`。32 条原始 JSON 样本的主客队、当地日期、当地时间和全场比分由 ChatGPT 独立对照一致。数据库至 RAW 全链路由 Codex 验证；ChatGPT 未独立重跑该链路。原验收报告、样本及历史状态保留。原总纲 Blob 为 `80b8d096eaf789968c68b0837b353319177dd7e5`。 [审批例外](../docs/decisions/ADR-002.md) · [需求增补](../docs/requirements-addendum-001.md)

## P2-01 至 P2-07

| ID | 工程自验 | 证据 |
|---|---|---|
| P2-01 | PASS | M01–M03 验证解析 Poisson、Dixon–Coles 低比分项、非法输入拒绝、尾部及极端比分 logPMF。 |
| P2-02 | PASS | M04 验证网格和尾部概率质量、WDL、BTTS、总球与 TopK。在概率不合法时拒绝生成预测。 |
| P2-03 | PASS | M05–M07 覆盖可复现拟合、参数约束、冷启动、中立场、全零及优化异常。按 B2 → B1 → B0 降级并记录原因。 |
| P2-04 | PASS | T01–T06 和 P1 PIT 回归覆盖同场和未来信息排除、严格与 D+2 边界、LIVE 观察时间、快照重读、赛期与身份。模型写入角色无标签表读权限。 |
| P2-05 | PASS | E01–E04，真实英超 73 场和德甲 79 场的各三个窗口，三模型逐场评分、配对、分母和失败原因齐备。 |
| P2-06 | PASS | REP01，真实英超两种策略共 146 份输入和 438 份完整预测重复复算，哈希一致。 |
| P2-07 | PASS | DB01–DB03，PostgreSQL 权限、跨命名空间约束、不可变触发器、并发幂等及内容校验，验证真实 P1-R1 卷升级和旧引用。 |

**专项扩展**。D01 校验授权、CSV 和上游内容哈希、已审核 manifest 篡改以及错误的公开收据。D02 实测 REAL 29 个联赛、107 个联赛赛季、35,084 场常规完赛；17,060 场有严格比分公开上界。联赛数和场次数超过扩展目标；部分联赛近五季只有部分覆盖，完整性记 `PARTIAL`。缺少许可、常规身份或历史时点证据的候选在机器覆盖记录中保留具体阻塞。 [真实来源和政策拒绝](p2-logs/SOURCE_POLICY_REJECTIONS.txt) · [数据覆盖](P2_DATA_COVERAGE.md)

## 验证输出

本地 pytest 共 **73 通过、0 失败、0 跳过**，其中 34 项单元、39 项真实 PostgreSQL 集成。包括原 P0、P1、P1-R1 的 46 项原有测试。uv 锁定安装、Ruff、mypy、Docker/Compose 验证和 P0 物理卷迁移通过。独立临时 Compose 项目执行 P1 真实导入、P1 PIT 和 P1-R1 证据重放。P1 PIT 输出的退出码 2 为脚本断言的拒绝分支。 [单元与静态测试](p2-logs/UNIT_AND_STATIC.txt) · [PostgreSQL 集成](p2-logs/POSTGRES_COMPOSE.txt) · [P0 升级](p2-logs/P0_VOLUME_UPGRADE.txt) · [P1 导入](p2-logs/P1_REAL.txt) · [P1 PIT](p2-logs/P1_PIT.txt) · [P1-R1 重放](p2-logs/P1_R1_REAL.txt)

受验旧卷从 `0003_p1_evidence` 原地升至 P2 head `0005_p2_test_roles`。扩展入库后再次比对旧集群标识、五张证据表的记录指纹，并从原快照重读 22 个输入引用，核对两季转换 CSV 及上游 JSON 的四份实际 RAW 文件哈希。真实数据库的健康、历史查询和只读研究查询通过。重启真实 PostgreSQL 后重新读取模型、预测和回测，并用 CLI 复核训练、预测与评分的幂等结果。 [研究注册表重启](p2-logs/REGISTRY_RESTART.txt) · [真实卷指纹和读回](p2-logs/P1_R1_RETAINED_VOLUME.txt) · [健康及查询](p2-logs/REAL_HEALTH.txt)

GitHub Actions 在本报告提交前为 `NOT_RUN`。完整实验输入、参数产物和原始数据留在本地数据卷；仓库提交报告、最小公开源收据、抽样预测和逐场审计引用。 [分支 Actions](https://github.com/yanmingw67-dotcom/soccer/actions?query=branch%3Ap2-review) · [机器验收结果](P2_ACCEPTANCE.json) · [回测结果](P2_BACKTEST.md) · [复现命令](../README.md#p2-统计研究复现)

## 保留门槛

- 正式优胜验证为 **BLOCKED**。保留至少 1,000 场独立冻结评价、时间窗口、改进及置信区间要求、覆盖门槛和后续前瞻影子。各模型保持研究版本。
- 当前统计引擎离线运行。中国竞彩足球专项来源识别、赛事编号、在售状态、市场快照及 Agent 能力均留待下一阶段授权。
