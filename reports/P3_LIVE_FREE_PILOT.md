# FRA P3-LIVE 免费真实数据试点

受验运行基线为 `d518b3fd237ab1812d71e57f0bb2ef5c20cf311c`。项目负责人于北京时间 2026-11-30 确认两家供应商英超试点的使用权限，并单独确认 Football-Data.org 西甲试点。授权范围包括免费请求、本地留存和内部统计。费用上限 0。DeepSeek、模型外送、竞彩及其他联赛的实际采集需各自授权。

## 账户与覆盖

| 数据源 | 实际观测 | 当前限制 |
| --- | --- | --- |
| Football-Data.org v4 | 英超和西甲已使用真实 Key 连通。目录返回 13 项，其中 12 项标记 TIER_ONE。西甲请求返回分钟余量 9 和计数器重置 60 秒，与公开 Free 限额一致。 | API 样本未返回账户结算套餐名。TIER_FOUR 条目及其权限未验证。除英超和西甲外，目录条目尚未逐联赛实测。 |
| API-Football v3 | `/status` 明确为活跃 Free，100 次／日，响应头 10 次／分钟。最后一次历史首发重试后日剩余 94、分钟剩余 9。 | 英超 2026/27 赛程、排名均返回 HTTP 200 且 `errors.plan`。实际免费赛季范围提示为 2022–2024 起始年，联赛目录中的当前季能力标志仅说明该联赛供应能力。 |

Football-Data.org 目录返回的 TIER_ONE 代码为 `BSA、ELC、PL、CL、EC、FL1、BL1、SA、DED、PPL、PD、WC`。另返回 `CLI` 并标记 TIER_FOUR。目录层观察与赛季实际取数分开记录。英冠等可按历史覆盖与供应商授权另排试点，复杂杯赛、附加赛继续隔离。

[Football-Data.org 配额说明](https://docs.football-data.org/general/v4/policies.html) · [API-Football 账户与限流文档](https://www.api-football.com/documentation_v3) · [Football-Data.org 使用条款](https://www.football-data.org/client/register) · [API-Football 使用条款](https://www.api-football.com/terms)

## 英超数据质量

| 项目 | 实测 |
| --- | --- |
| 当前赛季身份 | `PL / 2021`，2026/27，供应商赛季 ID `2502`。20/20 队唯一对应既有 FRA 规范球队，含官方升班球队。 |
| 采集范围 | 一个滚动窗口取得 30 场，20 场 `TIMED`、10 场 `FINISHED`。正式入库 30 个唯一来源 ID、30 个 FRA 比赛及 30 条赛程版本，0 拒绝／隔离。 |
| 赛程及比分字段 | 30/30 有联赛、赛季、赛事 ID、阶段、状态、主客队 ID 和带时区的 `utcDate`。10/10 完赛有 `REGULAR` 和两侧 `score.fullTime`。20 场未开赛均无完赛比分。 |
| 重复及更新 | 相同配置重取后原生 SHA-256 一致，复用原入库批次。新增采集回执，赛事 ID 和赛程版本数仍为 30。两次观测之间未发生可验证的改期或比分修订。 |
| 排名 | `TOTAL`、`HOME`、`AWAY` 各含 20 队。FRA 采用 `TOTAL.table[].position/team.id`，用正式比赛主客 UUID 和精确开球绑定 20 场，入库 40 条排名因子。 |
| 阵容和伤停 | Football-Data.org 当前季球队名单映射了 550 个供应商球员 ID 到本地稳定 UUID，0 冲突。开启展开选项后，未来与完赛详情各抽查 1 场，均缺首发字段。球员名单仅用于身份映射。当前季 API-Football 受套餐约束；REAL 赛前首发与伤停各入库 0 条。 |
| API-Football 历史诊断 | 2024/25 样本获取 10 场赛程赛果、1 张积分榜。单场获得双方各 11 个首发和 4 条 `Missing Fixture`。首发首次读超时，重试成功。历史样本独立留存，未用于当前赛事因子或把事后响应记作赛前可用。 |

API-Football 实际响应外层包括 `get/parameters/errors/results/paging/response`。历史样本的比赛、排名、首发和伤停分别使用 `fixture/league/teams/score`、`league.standings`、`team/startXI[].player`、`fixture/league/team/player`。历史首发和伤停的观察时点属于本次试点。

[英超官方赛制、球队和当季名单](https://www.premierleague.com/en/news/4365156/new-to-the-premier-league-heres-all-you-need-to-know) · [官方 380 场赛程](https://www.premierleague.com/en/news/4675097/all-380-fixtures-for-season-202627-premier-league-season)

## 英超真实统计预测和 PIT 核对

20 场不同的真实未开赛比赛在北京时间 2026-11-30 21:58 冻结为 `STATISTICS_ONLY`。计划开球窗口为北京时间 12-02 04:00 至 12-07 00:30。逐份复算 20 个报告哈希和 60 个 B0/B1/B2 分布哈希，全部一致。6 场触发冷启动，B1 和 B2 保留回退原因。报告和每个预测分布留在本地忽略目录。

20 份快照共核对 30,600 条训练引用。训练的可用、观测和直接上界时序违规均为 0，目标自身进入训练的违规为 0。15,200 条历史证明引用使用已核验发布凭证，按契约无直接时间上界字段。10 条新赛果均在首次观测后进入其他比赛的训练引用，首次观测时间与可用时间一致，且完成上界晚于至少 90 分钟的比赛时间。赛前排名均在各自截止时间内。实际开球将在赛后凭独立证据另核。

[脱敏机器审计](p3-live-audit/free-pilot.json) · [本地操作方式](../docs/p3-live-configuration.md)

## 西甲扩展结果

另获项目负责人西甲免费授权后，Football-Data.org 以 `PD / 2014` 和供应商赛季 ID `2518` 接入 2026/27 常规赛。20/20 球队绑定既有 FRA 实体。两处供应商名称差异通过联赛官方名单、俱乐部身份及既有球队键显式核对。建立 528 个供应商球员 ID 到本地 UUID 的映射，0 冲突。首次球队目录请求发生 TLS 连接超时，后续重取成功。

滚动窗口取得并正式入库 23 场，其中 14 场 `TIMED`、9 场 `FINISHED`，0 拒绝或隔离。重取复用了原入库批次，赛事和赛程版本仍各为 23。28 条排名因子进入 14 场比赛。14 场统计报告于北京时间 11-30 22:06 冻结，计划开球窗口为 12-01 04:00 至 12-10 03:00。14 个报告哈希、42 个分布哈希一致，2 场冷启动。21,266 条训练引用和报告使用的因子均通过时点核对。9 条新赛果首次观测后进入其他比赛的训练。两次观测间未出现真实改期或比分修订。

[西甲官方 2026/27 赛程](https://www.laliga.com/calendar-2026-2027/laliga-easports)

## 部署与验证

- 原历史项目 `fra-p1-real-final` 的数据库版本为 `0007_p2_r1_snapshot_acl`。以其 37,234 场 REAL 赛事实体为底座，建立独立 Compose 项目 `fra-p3-live` 和 PostgreSQL 卷。副本迁移至 `0010_p3_native_attempts`，原项目继续保留。数据源配置目录和机密文件分离挂载。API 绑定本机环回地址并通过就绪探针。
- 实测入库合计 53 场、19 条常规时间赛果、68 条排名因子。共冻结 34 份 `STATISTICS_ONLY` 报告，102 个分布均复算哈希并校验胜平负概率归一。合计 51,866 条训练引用，无时点或目标自训练异常。8 份报告保留冷启动或回退记录。用于复核的真实概率和供应商原始响应留存本机，Git 材料包含聚合计数、请求状态、运行标识和哈希。
- 本轮重新执行 158 项自动化测试，97 单元、44 原 PostgreSQL、16 P3 PostgreSQL、1 Chromium 全部通过。Ruff、mypy 和 Web 构建通过，P3 容器隔离与 PostgreSQL 停机恢复通过。

## 剩余阻塞

**P3 整体 BLOCKED，完整 Agent 前瞻 0/10。** DeepSeek 未配置，离线预检返回未授权，真实调用 0。模型调用、外送及费用预算获批后，先试一场，再累计 10 场。已冻结的 34 份统计报告单独计数。API-Football 免费档不覆盖英超当前赛季，首发、伤停仍需具备授权和时效证据的当前季来源。本轮未采购套餐。C01/C02 继续单独等待竞彩授权及真实独立核验。
