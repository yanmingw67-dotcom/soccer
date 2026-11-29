# P1 历史数据设计

本设计补充 [P1 任务书](p1-development.md) 和 [开发总纲](development-plan.md)。总纲验收门槛保持原样。Alembic `0002_p1_history` 继承 `0001_p0_baseline`。表、索引、权限和触发器均由 [迁移](../backend/migrations/versions/0002_p1_history.py)定义。

```mermaid
erDiagram
    data_sources ||--o{ raw_artifacts : observes
    raw_artifacts ||--o{ import_batches : inputs
    import_batches ||--o{ import_attempts : attempts
    import_batches ||--o{ raw_records : preserves
    import_batches ||--o{ data_issues : diagnoses
    import_batches ||--o{ quality_reports : measures
    raw_records ||--o| row_outcomes : classifies
    competitions ||--o{ seasons : contains
    seasons ||--o{ source_seasons : mapped
    data_sources ||--o{ source_seasons : supplies
    data_sources ||--o{ team_aliases : names
    teams ||--o{ team_aliases : resolves
    seasons ||--o{ matches : contains
    teams ||--o{ matches : participates
    matches ||--o{ match_source_links : identifies
    matches ||--o{ match_revisions : schedules
    matches ||--o{ match_results : scores
    matches ||--o{ match_observations : describes
    row_outcomes ||--o{ match_source_links : proves
    row_outcomes ||--o{ match_revisions : proves
    row_outcomes ||--o{ match_results : proves
    row_outcomes ||--o{ match_observations : proves
```

## RAW、证据与批次

RAW 目录按 `real`、`simulated`、`test` 划分。每个类别以 SHA-256 为地址，临时文件落盘后通过硬链接原子发布，再校验内容。以只读方式从可信目录文件描述符逐级解析，拒绝符号链接和父目录穿越；上传入口只接受显式文件。单文件 16 MiB，单批 20,000 条 CSV 记录。原始行保留 CSV 起始物理行、原字段结构及其哈希。JSON 快照经转换时同时存原版对象，派生 CSV 与上游 SHA 和 URI 一并记录。多处观察同内容保留来源 URI 与真实观察时点关系。

同一命名空间的写入由事务级 PostgreSQL advisory lock 串行化，批次唯一键绑定来源、内容哈希、解析版本及规范化 manifest 哈希。原始文件再跑复用已终态成功或部分成功批次，并记录尝试；失效的批次保持 FAILED 且可恢复。一个坏行的标准化操作使用 savepoint，诊断及 RAW 行保留。批次级错误回滚 RAW/标准写入并保留失败状态，进程中断回滚未提交批次。原始文件先原子落盘，提交前再次校验；异常中断可能遗留未引用的内容对象。维护时先停相关写入，核对 `raw_artifacts` 的对象及上游引用，再依备份策略人工清理孤儿。

## 身份与修订

核心外键含 namespace，标准证据的延迟外键还核对 RAW 行与实际 match_id。UUID 内部键固定。来源赛季映射唯一；赛事与赛季须一致，主客队必须不同。名单取当季实际来源；显式审核的别名限定提供方、联赛及有效期，重叠时要求规范名只能指向一个实体。球队改名或升降级以证据复用既有 canonical key 和固定名称，别名记录保留当时名称。缺失、不确定或冲突映射隔离。CSV 提供者 ID 优先；固定赛制的双循环可用赛季与主客关系识别，换日期不产生新身份。相同方向的未知重赛及未经证明的跨来源匹配隔离。

赛程和比分各自追加版本并永久保存来源。确证的早期赛程与后观察到的完赛状态分开。只在有核实依据时接受修订，缺少可信历史发布时间的变动按第一次实际观察时点记录。结果取消或撤回用无比分版本保留。相同值的重复证据可在 RAW 行和 outcome 追溯，无需复制比分版本。不同内容但不可判定的修订进入问题表，保留原来已证明的历史版本。原始行和修订由 DB 触发器拒绝覆盖。索引支持命名空间、比赛、可用时间与队伍筛选。

## PIT 查询

`backend.app.features.pit.PitQuery` 与 `inspect_pit` 是后续消费入口。读操作在单个 repeatable read 快照内，以目标联赛为默认范围，可显式提供联赛及队伍筛选。先限制类别、可用时间和模式并排除目标比赛，再过滤不可成立的时间线，最后选 cutoff 时点可见的最新修订，同一可用时刻互相冲突的数据拒绝。结果与赛程输出包含精确版本 ID、来源、原始行哈希及时间依据。冻结条件及实际输入计算 SHA-256，查询运行时间和诊断计数独立于输入哈希。原输入比分可通过 `read_input_refs` 读取不可变记录；目标赛程按已保存的修订 ID 在 `match-inspect` 中核对。迟到的可信历史证据可能改变重新回放结果，核对时比较两个 hash 与 refs。

最小读模型按目标主客队分别统计过去 N 场，并按主客场集计进失球。只有常规完赛比分进入模型示例；市场、xG、阵容等字段全部保持排除。无早期赛程证据的目标查询返回明确错误。更多时间口径见 [数据契约](data-contract.md)。

## 数据库最小权限

| 角色 | 权限 |
| --- | --- |
| `fra_bootstrap` | 初始化 DB、角色、卷和受控升级。仅 PostgreSQL 运维使用 |
| `fra_migrator` | 拥有 `fra` schema、迁移版本及表，执行受控 DDL |
| `fra_import` | 在 `fra` 中 SELECT 和 INSERT，允许更新批次状态列，无法任意 DDL、修改或删除历史 |
| `fra_api` | 只读查询所需表及 RAW 追溯列。RLS 限制为 REAL；无 RAW 行内容和写权限 |

`/health/ready` 校验当前 head、必需表及列权限；失败返回 503。Compose 中导入进程为 UID 10001，仅 RAW 命名卷可持久写，输入只读绑定到 `/input`，数据库端口仍不映射。P0 已有卷升级使用 [README](../README.md) 的受控角色初始化，再迁移至 P1。
