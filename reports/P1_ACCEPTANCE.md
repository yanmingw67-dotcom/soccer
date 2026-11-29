# FRA P1 工程验收报告

**结论**　P1-A、P1-B、P1-C、P1-D 的开发及自动化验证完成。英超两季真实数据验证完成，P1-05 人工源对照为 BLOCKED，P1 尚待独立验收。

**分支／基线**　`p1-review`，父提交 `8b4618f85b7a883270f4fce698507e3fe106cae7`。本报告随 P1 同一提交；完整受验提交可用 `git log -1 --format=%H -- reports/P1_ACCEPTANCE.md` 得到。仅加入验收文件前实测 Git tree 为 `ce0c03e6ee8908dcf598a3aab3cacb677ba23c0b`。总纲 Blob `80b8d096eaf789968c68b0837b353319177dd7e5`，P0 报告及证据无差异，附件副本逐字节核对。 [宿主输出](P1_UNIT_OUTPUT.txt)

**执行环境**　2026-11-29，北京时间。真实数据取得时点及实测命令时钟见来源记录和各输出。宿主 macOS 26.3.1 arm64；Docker Engine 29.6.1 Linux arm64，Compose v5.3.0，Docker VM 8 CPU、8,321,798,144 字节内存。Python 3.12.14、uv 0.12.18、FastAPI 0.165.0、SQLAlchemy 2.1.9、psycopg 3.3.9、Alembic 1.20.1、PostgreSQL 17.12、pytest 9.2.0、Ruff 0.17.6、mypy 2.4.1。依赖锁保持原版本。P5 目标容量压测为 NOT_RUN。

## 总纲验收矩阵

| 验收项 | 自验状态 | 实际证据 |
| --- | --- | --- |
| P1-01 两个连续完整赛季 | PASS | D01。两季各 20 队、380 场，赛季对阵网格、总进球与官方核验；真实导入 760 场、严格 PIT 0、条件候选 19。两季导入、数据库查询和审计命令退出 0。 [质量报告](P1_DATA_QUALITY.md) · [真实导入](P1_REAL_IMPORT_OUTPUT.txt) |
| P1-02 幂等、歧义及冲突 | PASS | D02–D05。真实 PostgreSQL 连续及并发重跑保持 UUID 和版本；重复原行、相同结果的不同文件保留证据；歧义隔离、获准映射可重跑、升降级身份复用、无依据重赛隔离。真实两季重跑保持总数。 [集成结果](P1_INTEGRATION_OUTPUT.txt) · [真实导入](P1_REAL_IMPORT_OUTPUT.txt) |
| P1-03 真实来源链完整 | PASS | D01、D08、D09、API01。上游和派生 CSV SHA-256、RAW 行哈希、日期时区、主客、比分与状态可查。数据库和 REST 各核对 380 场／季，32 条真实样本自动源对照无差异；人工复核在 P1-05 独立记账。 [来源清单](../docs/data-sources.md) · [真实样本](P1_SAMPLE_AUDIT.csv) |
| P1-04 异常及边界处理 | PASS | D03–D10，PIT01、PIT03、PIT05。改期、身份误拼、非法比分/CSV、非完赛状态、日期/时区边界、原始文件篡改、数据库回滚及中断恢复通过。 [单元结果](P1_UNIT_OUTPUT.txt) · [集成结果](P1_INTEGRATION_OUTPUT.txt) · [Compose](P1_COMPOSE_OUTPUT.txt) |
| P1-05 至少 30 条真实人工核验 | BLOCKED | 已提交 32 条按赛季分层的源定位和自动比对证据，人工逐条核验为 NOT_RUN，等待独立审核者补录。 [抽查清单](P1_SAMPLE_AUDIT.csv) |
| P1-06 PIT 防泄漏及类别隔离 | PASS | PIT01–PIT09 和 D10 全通过。实测两个真实 cutoff、两种策略及一致哈希；旧时点 LIVE 及赛后 cutoff 有预期错误码，CLI 返回 2。 [集成结果](P1_INTEGRATION_OUTPUT.txt) · [真实 PIT](P1_PIT_OUTPUT.txt) |
| P1-07 质量、验收包及回归 | PASS | 本地锁定、lint、mypy、单元、集成、生命周期、真实导入及物理 P0 卷升级已运行并通过；下表可追溯各执行命令。GitHub 托管状态随提交推送产生，提交前记录为 NOT_RUN。 [分支 CI](https://github.com/yanmingw67-dotcom/soccer/actions?query=branch%3Ap1-review) |

## 实际执行与测试映射

| 命令 | 对应验证 | 实测结果 |
| --- | --- | --- |
| `uv lock --check`、`uv run --offline --locked ruff check .`、`uv run --offline --locked mypy` | 依赖、静态检查、类型约定 | 退出 0 |
| `uv run --offline --locked pytest -v tests/unit` | P0 单元、D08、D09、OPS02 | 12 通过，0 失败，0 跳过 |
| `bash scripts/verify-p1-compose.sh` | P0 集成与生命周期、D01 授权拒绝、D02–D07、D09–D10、PIT01–09、API01、OPS01–02 | pytest 25 通过，0 失败，0 跳过；脚本退出 0 |
| `bash scripts/verify-p0-volume-upgrade.sh` | OPS01，用受验 P0 的 Compose 及 PostgreSQL 初始化脚本创建旧卷后原地升级 | 退出 0；`0001_p0_baseline` → `0002_p1_history`；集群 ID 与哨兵数据保留 |
| `bash scripts/verify-p1-real.sh data/p1 <本地环境文件> <复核项目名>` | D01、D02、P1-03、API01、OPS03；源对照准备 | 退出 0；每季数据库及 REST 一致；两季合计 32 条真实样本自动一致 |
| `bash scripts/verify-p1-real-pit.sh data/p1 <本地环境文件> <复核项目名>` | 真实回放、严格与保守策略、冻结输入与赛后拒绝、OPS03 | 脚本退出 0；负例命令退出 2 且错误码符合预期 |

pytest 合计 **37 项通过、0 失败、0 跳过**，含 11 项原 P0 回归用例。集成数据为独立 Compose 项目及卷中的 TEST/SIMULATED 合成夹具；真实数据单独使用真实专用库和 RAW 卷。源获取、导入、验证详情与实际耗时、峰值 RSS 见 [质量 JSON](P1_DATA_QUALITY.json)、[真实导入输出](P1_REAL_IMPORT_OUTPUT.txt) 及 [PIT 输出](P1_PIT_OUTPUT.txt)。峰值 RSS 为导入或查询进程实测，未外推到数据库全栈。

- D01 真实导入及合法性由真实数据命令和来源登记录证明。D01 的合成测试覆盖拒绝未经批准的 REAL 来源。
- D02、D03、D04、D05、D06、D07、D09、D10 直接对应 `test_Dxx_*` 条目；D08 对应单元日期及 DST 测试、集成 UTC 与纯日期场景。
- PIT01–PIT09 直接对应 `test_PITxx_*` 条目，附有冻结输入、防未来错时修订抢占、同场标签隔离等断言。
- API01 对应 `test_API01_*`、真实 REST 分页全量核对；OPS01 对应物理升级和容器重建；OPS02 对应 P0 回归、旧 schema/缺权/DB 不可用就绪检查及日志测试；OPS03 对应真实 CLI 运行资源。

## 变更与局限

P1 在 P0 上新增 RAW 内容寻址、版本化 CSV 适配、数据库来源/身份/修订/质量结构、时间受控 PIT 与历史比分示例、CLI/只读 REST、导入和 API 角色隔离。原先的 `verify-p0-compose.sh` 入口在 P1 转到包含 P0 覆盖的测试套件；P0 原始提交上的脚本和证据照旧可复现。工程源码和文档差异为 42 个文件，4,850 行新增、147 行删除，证据另随同提交。 [P1 数据模型](../docs/p1-data-model.md)

首轮实测发现未指定联赛会混读其他联赛、批次重跑的 ID 类型不一致、真实导入相对路径被 Compose 识别为卷名。已修复并完整复测。真实来源对常规完赛结果覆盖完整，历史可用时间和可追证的早期赛程仍有限；19 条为条件口径候选，完整历史 PIT 覆盖仍不可用。扩大到五大联赛五季属于后续数据覆盖方向。公开分支只含来源元数据、样本、代码与证据；原始整季 JSON/CSV、容器密码、本机私密路径保留在本地。

## 独立复验

P0 既有卷及离线测试见 [README](../README.md)。先核对许可和两个上游文件的固定 SHA，再运行真实导入和 PIT 脚本；比对日期、比分、证据和场次数。数据库自动生成的 UUID 只用于相同部署的证据核对。再逐项核对 32 条样本中的至少 30 条及边界，填写人工证据。提交前 Git 状态为 `p1-review`、基线已核对，源码变更清洁通过 `git diff --cached --check`。

```bash
git status --short --branch
git log -1 --format=%H -- reports/P1_ACCEPTANCE.md
git diff --stat 8b4618f85b7a883270f4fce698507e3fe106cae7 HEAD
```

测试资料文本对宿主私密路径和控制台行尾空白作必要脱敏。P1 开发提交后停止，等待 ChatGPT 独立验收和用户的下一阶段授权。
