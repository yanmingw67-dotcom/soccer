# P3-R1 多数据源接入方案

后续阶段的供应商原生接入和普通赛事流程见 [P3-LIVE 配置与操作](../p3-live-configuration.md)。本页保留 R1 的归一化入口和历史调研。

2026-11-30 核对公开资料。以下为候选来源及启用条件。当前登记的真实数据和模型授权均为 BLOCKED，接入流程已用 TEST 验证。

| 用途 | 候选来源及格式 | 覆盖、限制和审批条件 |
| --- | --- | --- |
| 中国竞彩足球开售及开奖 | 中国竞彩网公布赛程、编号、状态、开球和开奖。优先取得官方或获授权服务商提供的机器可读清单，保留原业务日和官方编号。 | 公开站点无本项目已获授权的批量接口。须确认数据导出、自动读取、留存、研究、衍生输出、更新承诺、费用和限额。保持 BLOCKED。 |
| 全球未来赛程和赛果 | Football-Data.org v4 返回 JSON。以 competition.id、season.id、match.id、主客队 id 及 utcDate 做归一化。仅用受覆盖的常规赛阶段及可证明的 90 分钟比分。 | 免费档官方文档列每分钟 10 次，Standard 30 次，更高档 60 次。公开覆盖含英超、欧冠等，P3-R1 正式桥接限已核验双循环常规赛，欧冠等复杂赛制隔离。须确认授权留存、来源署名、研究、衍生输出、凭据和套餐价。 |
| 阵容、伤停和赛前背景 | API-Football v3 的 fixtures/lineups、injuries、standings 可分别规范化为结构化因子。赛前新闻优先用具原始公告及来源时间的球队或联赛公开声明，由可信流程提取受限的赛前线索。 | API-Football 定价页列免费 100 次/日、Pro 7,500 次/日及 16 美元/月，价格未含 VAT，免费存在赛季限制。阵容可在赛后才出现，依实际收到的可信时点准入。核对覆盖、许可、请求头及额度。禁止直接转售原始数据。新闻需单独确认留存、提取及外送权利。 |

- [竞彩网赛程](https://www.sporttery.cn/jc/zqszsc/) · [竞彩网开奖](https://www.sporttery.cn/jc/zqsgkj/)
- [Football-Data v4 Match](https://docs.football-data.org/general/v4/match.html) · [请求限额](https://docs.football-data.org/general/v4/policies.html) · [覆盖](https://www.football-data.org/coverage) · [注册条款](https://www.football-data.org/client/register)
- [API-Football v3](https://www.api-football.com/documentation-v3) · [条款](https://www.api-football.com/terms) · [定价](https://www.api-football.com/pricing)

## 数据包与核验

受授权的上游导出或同责任域归一化服务负责供应商认证、覆盖范围、字段和来源身份复核。FRA 的 HTTPS 适配器读取该服务提供的固定地址、禁止重定向、可用 Bearer，并把凭据保存在可信配置。供应商原生鉴权如 X-Auth-Token 或 x-apisports-key 留在上游归一化服务。上线前以合同、实际开售样本、字段和数据时钟完成联调。

- **竞彩** 使用包含 mode、generated_at、records 的对象。records 使用 LotteryFixture、LotteryMarket 和 Settlement，开售、市场及结算的来源时间分开。FULL 覆盖同一个来源配置声明的完整清单，DELTA 只更新列出的项目。
- **全球赛程与完赛** 使用 FixtureBatch，含 schema_version、mode、generated_at、fixtures。每条使用 event_id、league_id、season_id、home_id、away_id、home_name、away_name、UTC kickoff、状态及 phase。phase=REGULAR_SEASON 且映射审核通过时才进入 P1。FINISHED 必须有可信的完成证据时间和明确 90 分钟含补时比分。供应商只提供结束状态时，适配方可用已核实的首次完成观测作为完成时间上界，并记录来源；FRA 的准入可用时间仍由实际收到数据的时间决定。
- **阵容、伤停、排名和战术线索** 同样用 mode、generated_at、records，当前仅接受类型化 FACTOR 行。用已确认的来源赛事 ID 交叉索引 FRA 内部赛事，球队通过已审核跨表匹配，球员使用注册的稳定 UUID。新闻以已准许的结构化信号和核实的发布时点入库。
- 同一来源用独立 URL、范围、限流、每日额度及新鲜期。实时数据包使用带时区的 generated_at。过期、未来、乱序或同签发时间内容相冲突的数据包拒绝。实际收到的事实才可加入 PIT。全量中缺席的旧项目或传输失败后的旧清单不能触发自动研究。
- 对全球比赛，仅同一稳定来源 ID 自带修订关系。已存在赛事仅在经审核的联赛、赛季及双方实体和精确开球均一致时接上新来源。来源 ID 重用、未确认球队、杯赛或阶段不明进入隔离。既有赛程、比分、原始资料及预测不原地改写。

## 启用步骤

1. 为每个审批范围准备 P3 source key 和许可引用。全球正式赛事源还通过 fra_import 用 P1 Source 契约登记。P1 和 P3 的正式许可引用须一致。
2. 在可信配置目录准备 feeds.json 和 mappings.json，设置只读挂载目录 FRA_P3_CONFIG_DIR。FRA_P3_FEEDS_FILE 和 FRA_P3_LIVE_MAPPINGS_FILE 使用容器路径。只有可信进程注入 FRA_P3_LIVE_IMPORT_PASSWORD，值对应已有 fra_import 的凭据。权限或采购未批准时保持空值。
3. feeds.json 为数组。各项含 key、url、host、mode、interval、freshness、daily_requests、timeout，按需提供 token 与 retry。限流单位为秒，每日请求预算按北京时间核算，失败同样计入。启用重试须预留预算。
4. mappings.json 为 LeagueMap 数组。每个对象含 manifest、teams 和 format。manifest 沿用 P1、选择 mapped-csv 与 PROVIDER_ID，提供经审核的赛季日期、球队别名、授权及来源 URI。运行时生成归一化 CSV 与上游材料摘要。format 为 DOUBLE_ROUND_ROBIN_REGULAR_SEASON。teams 每项含 provider_id 和 canonical team_key。
5. 用可信登录执行以下流程。probe 只执行已登记及已配置的来源，为每个源记录独立的验证与日调用次数。调度默认关闭。完成验收后，用管理员配置开启允许的作业。

```bash
python -m backend.app.ingest source-register --source /p3-config/p1-source.json
python -m backend.app.p3 register AUTHORIZED_KEY FIXTURE APPROVAL_REFERENCE
python -m backend.app.p3 import AUTHORIZED_KEY /p3-config/sample.json --mode DELTA
python -m backend.app.p3 probe AUTHORIZED_KEY
```

开售源登记时使用 LOTTERY。只有允许向外部模型发送该来源所需投影时才加 --llm-allowed。真实 Provider 的 API Key、审批、目标域名、模型、单次输出限额和日 Token、调用及费用预留均需单独设置。费用预留为本地控制，结算以经供应商核对的用量和账单为准。
