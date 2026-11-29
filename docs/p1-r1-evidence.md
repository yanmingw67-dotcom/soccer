# P1-R1 历史证据补录与来源

本次从 `128fdb51de2de63771af6bc82b3395934c17f559` 执行 P1-R1。沿用原总纲和 P1 审查规则。用户既有批准范围是两季中已核实的常规完赛、可靠日期且无已知改期、重赛、争议或比分修订迹象的记录。仍按比赛当地 D+2 00:00 计算保守上界。

## 证据来源

| 来源 | 使用范围 | 复验路径 |
| --- | --- | --- |
| OpenFootball football.json，CC0 1.0 | 核对原 P1 比分与历史版本中的精确比分、当地开球时间和无比分赛程 | [P1 固定快照许可证](https://github.com/openfootball/football.json/blob/e6744429ee395bc86f247348c6184bb08d4eb361/LICENSE.md)。[已核实的公开推送清单](sources/p1-r1-public-pushes.json)逐项记录对应 Git 提交与事件 |
| OpenFootball england，CC0 1.0 | 2024/25 初始比赛日期与已提供的开球时间，用来排除日期或时间有变化的比赛。Git 履历作版本顺序和风险核对 | [固定许可证](https://github.com/openfootball/england/blob/9ee7a0c351805c99cc334478a9bf04b7d0432fec/LICENSE.md) · [初始比赛表](https://github.com/openfootball/england/blob/08e2a2d9560d77e89e8d4d8877131928fc4196f8/2024-25/1-premierleague.txt) |
| GH Archive 的公开 GitHub 推送事件 | 独立证明公开 `refs/heads/master` 已指向确切 Git SHA 的时间上界。仅保存该公开源的事件 ID、UTC 时间、分支和 SHA 等事实元数据 | [GH Archive](https://www.gharchive.org/) · [事件数据说明](https://github.com/igrigorik/gharchive.org#licenses)。项目的 MIT 许可覆盖代码和文档，事件档案可能含第三方权利；本项目仅匹配指定 OpenFootball 仓库，未保存无关事件或原始档案 |
| 英超官方资料 | 研究变更、重赛和赛果争议，交叉核对原 P1 赛季背景 | [官网](https://www.premierleague.com)为研究参照。已核对官网条款对数据库复用的限制，本次补录不将其赛程和文章批量导入 |

同一个公开快照可以为不同用途提供证据。具有全场比分且值和日期、时间均匹配时，使用经独立验证的公开推送时刻作为严格可用上界。快照只包含无比分赛程，且公开时刻早于与最终记录一致的开球时点时，才能作目标赛程证明。未独立证实公开时间的 Git 提交只用于查历史顺序、对比差异或证实此前的无比分版本，不能当作严格时间或赛前发布时间。新增 D+2 依据包括初始赛历同日、同一 Git 祖先链中相符的无比分记录、确证的正常全场比分、已检索版本中无相反证据。该筛查不声称掌握赛事的全部外部更改通知。

## 复现

在与 P1 相同的工作目录保留已获准的两季原始快照、派生 CSV 和 manifest。测试使用独立 PostgreSQL，真实复验应使用 P1 的实体数据卷或复建自己的 P1 数据。本地输入目录在 Git 忽略范围。已有 `data/p1/openfootball` 需要完整 Git 历史，可从公开仓库正常克隆或对浅克隆执行 `git fetch --unshallow`。克隆了固定提交祖先以后不需要外网运行补录程序。

```bash
mkdir -p data/p1/r1
git clone https://github.com/openfootball/england.git data/p1/r1/england
python3.12 scripts/p1_r1_evidence.py data/p1 docs/sources/p1-r1-public-pushes.json
bash scripts/verify-p1-r1-real.sh data/p1 .env <现有P1卷的Compose项目名>
```

每条补录的原始行哈希、史料指针、复核说明、许可、批准规则和 DB 观察时点可用 `evidence-inspect` 核查。公开分支提交了生成脚本、事件清单和汇总。全量赛事、证据包及凭据保留在本地数据目录。重跑前后原 RAW、标准赛程和标准比分以数据库 SHA-256 指纹校验；已有快照通过冻结引用读取。具体报告见 [P1-R1 验收](../reports/P1_R1_ACCEPTANCE.md)。
