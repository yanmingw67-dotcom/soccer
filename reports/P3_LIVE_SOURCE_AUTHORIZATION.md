# P3-LIVE 数据源授权与覆盖清单

英超及西甲的账户覆盖实测和授权范围见[免费真实数据试点](P3_LIVE_FREE_PILOT.md)。下列为初始公开材料和原生接口契约。

核验日期为北京时间 2026-11-30。覆盖和报价来自供应商公开材料。账户权限、数据覆盖率、实际延迟、账单和合同均待获批后验证。

| 优先级和来源 | 接口、鉴权与公开覆盖 | 公开套餐和接入成本 | FRA 权限待确认 |
| --- | --- | --- | --- |
| 1. 中国竞彩网／国家体育总局体育彩票管理中心 | 官方开售赛程及开奖公示，面向网页读者。未取得对外批量 API 规范、鉴权说明、下载格式、刷新承诺或限额。当前开售分母未知。 | 未查得公开数据套餐、免费额度或报价。可通过官方客服邮箱 `tcservice@sporttery.cn` 或 95086 转询书面授权与报价。 | 授权文件或接口、批量读取、双方身份映射、原始留存、内部研究、派生报告和外送用途分别确认。 |
| 2. Football-Data.org v4 | JSON，`https://api.football-data.org/v4`，`X-Auth-Token`。免费列表有英超、英冠、德甲、法甲、意甲、西甲、葡超、荷甲、巴甲和若干杯赛，共 12 项。总表另列日职和澳超，所选档当前赛季权限待核实。 | Free €0/月、10 次/分钟，含延迟赛程和比分、积分榜。Free + Deep Data €29/月、30 次/分钟，含阵容。Standard 定价页列 €49/月、30 项赛事、60 次/分钟，限流政策页列 Standard 30 次/分钟。付费档税另计（如适用），以账户额度及结账书面报价为准。 | 确认署名、审核所选联赛与赛季、留存周期、停订后的留存和引用、内部研究与模型外送。注册条款要求可见署名，限制取消后在自有站点或服务引用数据。 |
| 3. API-Football v3（API-SPORTS） | JSON，`https://v3.football.api-sports.io`，`x-apisports-key`。目录列英超、J1、K League 1、A-League 和欧冠。逐赛季 `/leagues` 返回阵容、伤停及排名能力标志，单场缺失率待测。 | Free US$0/月、100 次/日，赛季受限。Pro 7,500 次/日，直连定价页列 US$16/月，供应商入门指南列 US$19/月，均需在控制台确认期限和实付，定价页价格未含 VAT。 | API 订阅条款明确要求客户自行核对数据使用限制、向权利人取得所需许可。确认内部留存、研究、向模型发送及派生报告的书面范围。 |

官方资料：[竞彩网赛程](https://www.sporttery.cn/jc/zqszsc/) · [开奖](https://www.sporttery.cn/jc/zqsgkj/) · [官方声明](https://www.sporttery.cn/jczx/jcdt/20190326/3531780.html) · [用户服务协议](https://www.sporttery.cn/bzzx/20260410/10053082.html?gid=10) · [官方联系方式](https://www.sporttery.cn/jczx/jczq/fx/20200730/3001431.html)

供应商资料：[Football-Data.org 定价](https://www.football-data.org/pricing) · [覆盖](https://www.football-data.org/coverage) · [限流政策](https://docs.football-data.org/general/v4/policies.html) · [条款及注册](https://www.football-data.org/client/register) · [API-Football 定价](https://www.api-football.com/pricing) · [覆盖](https://www.api-football.com/coverage) · [条款](https://www.api-football.com/terms) · [原生 API 指南](https://www.api-football.com/news/post/how-to-get-started-with-api-football-the-complete-beginners-guide) · [控制台](https://dashboard.api-football.com/)

## 原生字段与 FRA 接入点

以下字段来自公开技术文档或公示概念，供编写适配时核对。

- **中国竞彩网**。开售及开奖是分开的业务资料。授权接口或文件须给出业务日、官方场次编号、联赛、主客、计划开球、销售状态、市场玩法及修订依据；开奖另保留结算和公布时间。FRA 对应 `LotteryFixture`、`LotteryMarket`、`Settlement`。实际接口字段名、格式、时区及鉴权均需官方样本确认。支持已有授权单位提供书面可转授、可留存的离线清单。浏览工具本轮打开赛程页超时，开奖页未返回可读取内容，未取数。既有 HEAD 记录保存在 P3 来源登记。
- **Football-Data.org v4**。`GET /competitions/PL` 的文档示例有 `id:2021`、`code:"PL"`、`type:"LEAGUE"`、`currentSeason.id`，及赛季起止日。`GET /competitions/{id}/matches` 或 `GET /matches?dateFrom=…&dateTo=…` 读取 `matches[]`。核验 `competition.id`、`season.id`、`id`、`homeTeam.id/name`、`awayTeam.id/name`、`utcDate`、`stage`。官方只对 `TIMED` 确认精确开球，`SCHEDULED` 要继续等时间确认。只有审定常规赛的 `FINISHED`、`score.duration="REGULAR"` 且 `score.fullTime.home/away` 均为有效整数时，才转换为 90 分钟完赛比分。供应商更新时间仅在证实含义后使用。缺少实际完赛时刻时，可按现有契约记录首次可信完赛观测的上界及来源。积分榜读取 `/competitions/{id}/standings` 的 `standings[].table[]`，并核对 `type`、`position`、`team.id` 和可用时间。赛程归入 `FixtureBatch`。
- **API-Football v3**。`GET /leagues?id=39&season=…` 核对 `seasons[].coverage.fixtures.lineups`、`coverage.injuries`、`coverage.standings`。先处理响应 `errors` 和 `paging`，再使用 `response[]`。`/fixtures` 对照 `fixture.id/date/status.short`、`league.id/season/round`、`teams.home/away.id` 和 `score.fulltime`，需要证明赛制及每个状态的比分口径。优先用于 `/fixtures/lineups?fixture=…` 的 `team.id`、`startXI[].player.id`、`formation`，`/injuries?fixture=…` 的 `fixture.id`、`team.id`、`player.id/type/reason`，以及 `/standings?league=39&season=…` 的 `response[].league.standings[][]`、`team.id`、`rank`、`update`。通过审核的身份、含义和观测时钟后进入 `FactorObservation`。空阵容、空伤停表及分页不完整须分别保留，空表不足以认定全员健康。
- **球队／联赛公告**。供独立对照或提取已获准的有限赛前信号。审批时指定主办方、官方页面或授权出口、时间证据和可留存范围。FRA 只收白名单结构化因子。独立英超对照入口为联赛官方 2026/27 赛季赛程与比分页。

技术参考：[Football-Data Match](https://docs.football-data.org/general/v4/match.html) · [Competition 和积分榜](https://docs.football-data.org/general/v4/competition.html) · [API-Football v3](https://www.api-football.com/documentation-v3) · [英超官方赛程与结果](https://www.premierleague.com/en/matches/premier-league/2026-27) · [现有 FRA 多源契约](../docs/sources/p3-r1-integration.md)

本次后续推进已用合成响应验证两家 API 的原生鉴权、查询参数和 FRA 格式转换。可信进程在保留源响应摘要、拒绝原因和实际采集时间的同时复用正式入库。账户覆盖、许可引用、赛季和实体映射、实际延迟仍须用授权样本复核。竞彩格式与权限仍待提供。含商业限制的源响应、合同及密钥留在授权环境。[原生接入指南](../docs/p3-live-configuration.md)
