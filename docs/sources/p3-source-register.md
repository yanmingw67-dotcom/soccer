# P3 数据源登记

核验日期为 2026-11-30（北京时间）。正式接入须有与用途匹配的许可、可复核的连接测试及源字段契约。

| 来源和主体 | 核验入口与已见字段 | 时效和范围 | 权利、成本及状态 |
| --- | --- | --- | --- |
| 中国竞彩网，赛程、赛果及奖金由国家体育总局体育彩票管理中心发布 | 公共赛程索引显示编号、联赛、主客队、开球、开售状态、胜平负和让球。终端 HEAD 测试赛程及开奖入口均 HTTP 200，浏览工具直接读取超时。 | 真实记录条数、起点、更新频率、字段完整性及接口限额未知。 | 自动抓取、留存、研究、外传和再分发许可均待核验。费用和凭据要求未知。真实接入 BLOCKED。 |
| 用户依法提供的竞彩文件 | P3 归一化 JSON 支持官方编号、业务日期、销售和赛程修订、市场截面和独立结算。 | 覆盖和更新须随交付文件证明。 | 等待书面许可及文件。TEST 已验证，REAL BLOCKED。 |
| Football-Data.org，Daniel Freitag | 文档提供赛事、赛程和队伍。未携凭据的终端 HEAD 请求 v4 competitions 返回 HTTP 200。 | 公布免费覆盖含欧冠及欧洲部分联赛。澳超列在总表，订阅覆盖尚未验证。日职、韩 K、具体赛季及刷新延迟均待核验。 | 官方注册条款要求归属声明和凭据保密。采集、留存、外传和研究用途按实际授权确认。未注册或付费。真实接入 BLOCKED。 |
| openfootball 历史档案，openfootball 社区 | 官方仓库标注 CC0-1.0。P2 另有独立 Football.TXT 准入登记。 | 以 P2-R1 审计为准。 | 原有 P2 许可及逐条时证沿用。全球历史统计，竞彩身份未知。 |

- [中国竞网竞彩足球栏目](https://www.sporttery.cn/football/list_1_5019.html) · [足球竞猜赛程](https://www.sporttery.cn/jc/zqszsc/) · [足球赛果开奖](https://www.sporttery.cn/jc/zqsgkj/) · [竞彩规则及编号](https://www.sporttery.cn/help/3196.html?gid=2)
- [Football-Data.org 官方覆盖](https://www.football-data.org/coverage) · [官方接入条款](https://www.football-data.org/client/register) · [v4 文档](https://docs.football-data.org/general/v4/index.html)
- [openfootball 官方仓库](https://github.com/openfootball/football.json) · [原 P2 覆盖报告](../../reports/P2_DATA_COVERAGE.md)

真实市场数据按玩法、奖金单位、盘口和首次观测保存。完整性以实际取得选项判断。结算进入隔离的赛后观测类型。
