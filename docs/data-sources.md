# P1 数据来源与许可

## 来源登记

2026-11-29 北京时间 17:36，Codex 在取得任何真实数据文件前核对提供方的许可和取得方式。用户随后批准任务书中的 D+2 保守上界仅用于具备证据的常规完赛记录。

| 来源 | 许可决定 | P1 实际操作 |
| --- | --- | --- |
| Football-Data.co.uk | 公开条款限定私人用途及学术研究，限制自动获取频率，并将 AI 训练项目列为非预期用途。对 FRA 后续研究和训练用途的授权依据不足。 | 仅保留 CSV 字段适配器。本次未获取该站赛事文件。 [提供方条款](https://football-data.co.uk/contact.php) |
| OpenFootball football.json | 提供方明确将数据、schema 和脚本以 CC0 1.0 提供；其权利范围内允许复制、转换和研究。公开 Git 仓库正常访问，无需登录、自动化抓取或购买许可。FRA 仅保存两季完整文件于忽略目录和本地数据卷，仓库保存来源、哈希、分层抽样及统计。 | 由 Codex 通过 Git 获取固定上游提交，离线派生 UTF-8 CSV。保留上游 JSON 和派生 CSV 内容哈希。 [固定提交许可](https://github.com/openfootball/football.json/blob/e6744429ee395bc86f247348c6184bb08d4eb361/LICENSE.md) · [提供方目录](https://github.com/openfootball/football.json) |

来源注册 [openfootball.json](sources/openfootball.json) 及 [2023/24](sources/2023-24.manifest.json)、[2024/25](sources/2024-25.manifest.json) manifest 记录来源 URI、原文件和 CSV SHA-256、时区、解析与映射版本、授权及 D+2 逐行允许列表。初次获取结束的实际观测时间为 `2026-11-29T09:39:41Z`。复验者应记录自己的实际观测时间。

## 赛季与时间语义

两个英超赛季各为 20 队主客场双循环、380 场。上游 `score.ft` 作为常规英超联赛全场比分，半场字段留在上游 RAW 对象。由原源赛季全量对阵网格、官方安排及官方赛季总进球 1,246／1,115 独立交叉核对。2023/24 Bournemouth–Luton 中止后重赛只保留赛季正式赛果，另有明确时间不一致的 Arsenal–Nottingham Forest；2024/25 Everton–Liverpool 延期，正式赛果均保留，此类记录排除 D+2。 [2023/24 官方统计](https://www.premierleague.com/en/news/4026417) · [2024/25 官方季报](https://annual-report-24-25.premierleague.com/) · [官方 2023/24 回顾](https://www.premierleague.com/en/news/4039318) · [2024/25 原始赛程](https://www.premierleague.com/en/news/4040106)

CSV 的来源当地时间按 `Europe/London` 解析。上游当前档案中的最终日期与时间只证明该档案现在包含该值。PIT 仅为两季首轮中 9 和 10 条与官方发布版日期、主客队和当地时间一致的比赛登记赛前赛程证据，官方页面只给发布日期，因此取发布日期后一天当地午夜作可用上界。这 19 场的比分应用用户批准的 D+2 例外。其余 741 条保留严格的未知历史可用状态。证据可查阅最初几轮正式手册及联赛页面，版本更新仍意味着需要复验范围。 [2023/24 官方赛程](https://www.premierleague.com/en/news/3537201) · [2023/24 官方手册](https://resources.premierleague.com/premierleague/document/2023/08/07/b7ce673f-fc5f-4bc3-911a-e6b32476c9dc/PL_Handbook_2023-24_DIGITAL_03.08.23.pdf) · [2024/25 官方赛程发布](https://www.premierleague.com/en/news/4040106) · [2024/25 官方手册](https://resources.premierleague.com/premierleague/document/2024/07/26/e6332e5a-4ca6-4411-bf01-9f8ab76c6fb4/TM1534-PL_Handbook-and-Collateral-2024-25_25.07_V2.pdf)

取得与复验具体命令见 [README](../README.md)，真实质量结果见 [P1 数据质量报告](../reports/P1_DATA_QUALITY.md)。
