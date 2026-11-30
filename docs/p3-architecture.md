# P3 架构与运行契约

FastAPI 工作台、可信资料、预测和 Agent 进程共享发行物，使用独立登录及网络。React、TypeScript 和 Vite 提供本地中文界面。LangGraph 运行有限节点，PostgreSQL 保存任务、检查点和不可变报告。APScheduler 负责触发，任务状态由 PostgreSQL 管理。历史数据、模型和评分函数沿用 P2。

| 角色 | 读 | 写 |
| --- | --- | --- |
| 工作台 fra_api | 已验收历史展示、命名空间内的 P3 成品和队列 | 创建、重试、取消、人工关联 |
| 可信资料 fra_p3_trusted | PIT 历史、源观测、模型产物、Agent 检查点 | 源登记和追加观测、赛前证明、证据投影、报告、任务状态 |
| 预测 fra_model | 同命名空间的证明和 P2 限列元数据 | B0、B1、B2 模型及预测 |
| Agent fra_agent | 正在租用且截止前的投影、任务状态和检查点 | Agent 状态、检查点和调用占用记录 |
| 评价 fra_eval | 冻结预测、模型、快照校验资料及比分修订 | 评价和回测 |

Agent 与预测服务各在内部网络，无历史 API、RAW 挂载或评价凭据。真实 Provider 中继只允许配置的 TLS 域名及端口，DNS 解析返回非公网地址时拒绝，默认中继关闭。P3 模型 RPC 检查规范化哈希、签发身份、目标、命名空间、cutoff、策略、开球和截止。现有离线回测仍由独立运维入口运行。

```mermaid
stateDiagram-v2
    [*] --> QUEUED
    QUEUED --> RUNNING
    RUNNING --> READY
    READY --> AGENT
    AGENT --> ANALYZED
    RUNNING --> ANALYZED: statistics only
    ANALYZED --> RUNNING: publish
    RUNNING --> SUCCEEDED
    RUNNING --> PARTIAL
    RUNNING --> EXPIRED
    RUNNING --> BLOCKED
    RUNNING --> FAILED
    QUEUED --> CANCELLED
    FAILED --> QUEUED: retry
    BLOCKED --> QUEUED: retry
```

三个专项并行，图内并发度为 2。综合节点只从专项的已验证引用中选择。模型输出为证据引用和分类。程序渲染事实值、定性说明和未知项。统计与市场值由可信服务加载。节点检查点绑定 run 和 attempt，租约到期可重领，复用同一输入已完成的节点。外部用量未知的调用仍占预算。

## 观测和截止

- 源身份由命名空间和源键确定。观测保存 RAW 字节哈希、来源键、观测及可用时间和内容哈希；每次变更追加。
- 竞彩身份由业务日期和来源赛事标识确定。销售状态、比赛状态、北京时间展示和全球赛事当地日期分别处理。
- 自动关联要求联赛和赛季、双方名称或已复核来源别名、精确开球一致且唯一。带阶段的记录进入待关联路径。人工复核追加操作人、依据、候选及撤销记录。
- 可用观测包括阵容、伤停、排名、战术、目标线索和来源 xG。新闻输入限获批的类型化枚举，缺可信发布时间时隔离。预计阵容标记推断。
- LIVE cutoff 取任务入库时点，默认最晚冻结时点为开球前五分钟。P3 源以真实首次观察为可用时点。历史训练沿用 P2 严格 PIT。冻结报告前核对最新赛程。终场比分及结算存独立观察类型，Agent 读取不到这些类型。
- 报告回读统计产物、分布哈希和完整网格。工作台分开显示历史回放和 LIVE。

## 额度和接口

可信调度进程用数据库锁协调实例。统计执行串行。每节点最多两次请求，每场最多八次。默认单请求输入预算 6,000 Token，输出预算 350 Token，网络超时 12 秒。每日请求、Token、成本上限及每次保守成本默认 0。支付额度按获批币种的微单位预留，供应商账单另行核对。队列默认 200 项。

工作台使用 Bearer 令牌，写请求校验 Origin。常用接口为 /api/v1/p3/matches、/api/v1/lottery/events、/api/v1/jobs、/api/v1/research/runs/{id}、/api/v1/p3/replay-predictions、/api/v1/sources/status 和 /api/v1/coverage。原 /api/v1/matches 保留历史契约。Provider 使用 OpenAI 兼容 Chat Completions HTTP 合约，真实供应商和计费待获批后联调。

[LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [APScheduler 指南](https://apscheduler.readthedocs.io/en/3.x/userguide.html) · [Vite 指南](https://vite.dev/guide/)
