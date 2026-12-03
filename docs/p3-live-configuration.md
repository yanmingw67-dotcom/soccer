# P3-LIVE 配置与操作

普通足球赛事通过工作台的“普通研究赛事”列表或 `MATCH_RESEARCH`／`BATCH_RESEARCH` 按 FRA 比赛 ID 提交。只要经授权的数据、证据与模型调用满足验收，普通研究可以计入 10 场。每日竞彩任务仍只接受确认开售且唯一关联的赛事，并在准备和发布时重新检查。C01、C02 继续单独验收。

## 1. 审批与本地配置

项目负责人应分别确认 Football-Data.org、API-Football 的采集、存储、内部研究、衍生报告和模型外送权限，给出授权引用、赛季及套餐调用额度。DeepSeek 单独确认模型调用、数据外送范围、留存条件、费率和预算。仅允许向模型发送 FRA 准入的有限结构化证据。供应商控制台及已核验报价见 [数据源授权与覆盖清单](../reports/P3_LIVE_SOURCE_AUTHORIZATION.md) 和 [DeepSeek 官方计价](https://api-docs.deepseek.com/quick_start/pricing/)。

以仓库根目录的 [环境变量示例](../.env.example) 为变量清单。在本地已有 `.env` 中补充新项目，或在新环境复制模板后将示例密码换为独立随机值。供应商凭据保存在本地 `.env` 或可信部署注入，配置与授权引用文件放在只读目录。Compose 只向可信进程注入数据 Key，只向 Agent 进程注入模型 Key。以下值可安全写入本地配置，括号中给出填写要求。

| 变量 | 本地设置 |
| --- | --- |
| `FRA_P3_CODE_COMMIT` | `git rev-parse HEAD` 得到的完整提交 |
| `FRA_P3_CONFIG_DIR`、`FRA_INPUT_DIR` | `./secrets/p3-live/config`。只挂载配置及来源注册文件，机密文件单独保存在宿主机 |
| `FRA_P3_FEEDS_FILE`、`FRA_P3_LIVE_MAPPINGS_FILE` | `/p3-config/feeds.json`、`/p3-config/mappings.json` |
| `FRA_P3_LIVE_IMPORT_PASSWORD` | 同一数据库内 `fra_import` 的已有机密值，用于正式赛程与赛果入库 |
| `FRA_P3_FOOTBALL_DATA_KEY`、`FRA_P3_FOOTBALL_DATA_DAILY_REQUESTS` | 获批后填写 Key 和正整数额度。默认空、0 |
| `FRA_P3_API_FOOTBALL_KEY`、`FRA_P3_API_FOOTBALL_DAILY_REQUESTS` | 获批后填写 Key 和正整数额度。默认空、0 |
| `FRA_P3_SCHEDULED`、`FRA_P3_SOURCE_REFRESH_ENABLED` | 首轮手动联调保留 `false`。后一变量用于既有单个归一化来源配置 |
| `FRA_P3_MODEL_ENABLED` | 默认 `false`，A4 获批且有对应密钥和预算后才设 `true` |

试点的两把数据 Key 支持从本地终端隐藏录入。脚本只写入 Git 忽略的 `secrets/p3-live/provider.env`，以空输入保留已有设置。Compose 依次传入本地运行配置和数据机密文件。读取权限仅对本机当前用户开放。

```bash
python3 scripts/p3-live-enter-data-keys.py
docker compose --project-name fra-p3-live \
  --env-file secrets/p3-live/runtime.env --env-file secrets/p3-live/provider.env \
  --profile p3 ps
```

在已有 P3 卷启动数据库后构建并迁移，然后启动 P3 服务。首次部署及 P2-R1 旧卷先按 README 创建或配置 P3 角色。复用已有 Compose 项目名和卷。

```bash
docker compose up -d --wait postgres
docker compose build migrate
docker compose run --rm -T migrate alembic upgrade head
docker compose --profile p3 up -d --build
```

## 2. 赛程与赛果

[数据源注册示例](sources/p3-native-source.example.json)、[来源配置示例](sources/p3-native-feeds.example.json) 和 [映射示例](sources/p3-native-mappings.example.json) 使用虚构联赛、ID、审批和日期。按批准的来源创建本地 `source-*.json`、`feeds.json`、`mappings.json`，从单个获批的双循环常规联赛开始。赛程来源每个联赛赛季一个独立 `key`，便于追溯和限频。配置要点如下。

- `native.provider` 用 `football-data-v4` 或 `api-football-v3`。固定 HTTPS 主机和供应商认证头由适配器选择。日期查询按 UTC，以 `lookback_days` 和 `ahead_days` 限定窗口。原生源使用 `mode=FULL`，语义为该来源和窗口内完整的合格子集，清单中消失的旧赛事或因子失去当前准入。供应商错误、HTTP 失败和不完整分页分别记录。遇到分页，缩窄赛程窗口后重试或保持隔离，直到可以拿到完整响应。
- `native.resource=fixtures`。Football-Data.org 的 `league` 是数字 competition ID，`season` 是请求的起始年，`season_id` 是响应的稳定 season ID。API-Football 的 `league` 和 `season` 分别为供应商数字 ID 和起始年。赛制或阶段未核验的比赛保留隔离记录。
- 本地 `mappings.json` 每个赛程项包含 `manifest`、`teams` 和 `format`。正式接入时 `dataset_kind=REAL`，补全真实赛季日期、联赛赛制、球队 ID、名称别名、别名有效期、审核人及证据。已有队使用 FRA 现有 `team_key` 和规范名称。`provider_competition` 为数字联赛 ID 的字符串，`provider_season` 对应 Football-Data.org 的 `season_id` 或 API-Football 起始年。REAL Manifest 的 `csv_sha256` 配置占位为 64 个零，导入时由程序替换为实际归一化 CSV 摘要，并绑定真实原生响应 SHA-256。P1 注册的 `terms_ref`、映射 `authorization_ref`、P3 注册引用和 feed 的 `approval_ref` 用同一审批 URI。
- `interval`、`freshness` 为秒，`daily_requests` 为每个源的本地配额。所有同供应商源还共享滚动 24 小时上限及至少 6 秒的请求启动间隔。失败请求占用配额。原生源在后续刷新重新尝试，单次刷新不自动重发。套餐账户中其他程序的耗用需预先扣除。

取得授权后导入 P1 注册文件，再注册 P3 来源。示例变量 `SOURCE_KEY`、`APPROVAL_REF` 替换为实际获批值。只有审批允许赛事及其历史结果衍生出的状态、近期表现和统计投影外送时才给对应来源加 `--llm-allowed`。如相关原生来源只获准内部使用，可提交仅统计研究。既有来源跨权限变更应先禁用原配置、核对留存范围，再按现有流程登记授权。

```bash
docker compose run --no-deps --rm -T importer source-register --source /input/source-fixtures.json
docker compose run --no-deps --rm -T p3-trusted python -m backend.app.p3 register \
  "$SOURCE_KEY" FIXTURE "$APPROVAL_REF" --llm-allowed
docker compose run --no-deps --rm -T p3-trusted python -m backend.app.p3 check-config feeds
docker compose run --no-deps --rm -T p3-trusted python -m backend.app.p3 probe "$SOURCE_KEY"
```

`check-config feeds` 校验本地格式、密钥是否存在、额度和赛程映射范围，返回源 key 与协议名。它不联网，也不替代正式审批。**`probe` 会发起一次真实供应商请求并尝试入库**，需已批准。首次探测成功后可用工作台的来源刷新入口或按 source key 提交 `SOURCE_REFRESH`。多源首轮刷新逐个执行，按限制留足间隔。接收时间来自受信 PostgreSQL 时钟，P1 观测／可用时间仍由正式入库决定。缺少可信供应商发布时间时，采集时间只证明此时见到该响应。首次可信看到 90 分钟完赛时记录完成时点上界。重复收取同一比分不会不断改写完赛时点。

## 3. 排名、首发与伤停

Football-Data.org 和 API-Football 可接积分榜。API-Football 另接按场次查询的阵容和伤停。每项单独注册 P3 FIXTURE 来源，与正式赛程来源分开，许可允许发送给外部模型时再加 `--llm-allowed`。因子无需另建 P1 数据源。

1. 先在 `GET /api/v1/p3/matches` 或工作台的“普通研究赛事”找到已入库比赛。用 `GET /api/v1/matches/{id}` 或 `importer match-inspect --match-id` 核对 FRA 赛季、主客 UUID、精确开球及正式来源 ID。以授权的第二来源确认供应商赛前因子对应的比赛和球员。同一球员在不同 feed 使用同一个经复核的 UUID。
2. 配置因子 feed 的 `competition_key`、`season_key` 与 `targets`。每个目标包含原生 `fixture`、FRA `match`、`kickoff`、供应商主客 ID `home`／`away`、FRA `home_id`／`away_id`；名单和伤停另填 `players` 中的供应商球员 ID 到稳定 UUID 的映射。排名可为同联赛赛季绑定多个未来目标，阵容与伤停每个来源配置绑定一场。改期或换轮次后，更新已复核的目标，重建可信工作进程加载文件。
3. 注册后逐源 `probe`，检查原生异常记录。体制不明的积分榜、超时、赛后才公开的名单、未映射球员和不确定伤停继续保留为缺失、隔离或降级。API-Football 的 `Missing Fixture` 是供应商缺阵报告；`Questionable` 不能写成已缺阵。阵容对于未达到完整首发名单的球队不生成已确认首发证据。
4. 赛前按实际采集时点刷新。若赛程、主客、联赛或赛季对不上，因子不写入。提交任务前完成所需来源采集，任务创建时间即研究截止时间，后来收集的数据不会补入这次冻结。不得把无伤停记录解释为全队健康。

## 4. DeepSeek Flash

DeepSeek 密钥通过本地终端隐藏输入，单独写入 Git 忽略的 `secrets/p3-live/model.env`。费用与外送获批后再将独立机密文件加载给模型运行环境。模型出口仍走固定 TLS 中继。

```bash
python3 scripts/p3-live-enter-data-keys.py --deepseek
python3 scripts/p3-live-deepseek-preflight.py
```

从仓库根目录运行上述命令。录入脚本使用隐藏输入。预检脚本读取本地试点的 `runtime.env`、`agent-settings.env` 和 `model.env`，移除同名父进程环境变量，重建出口中继并创建一次性 Agent 容器。通过一次性校验确认容器加载本地机密文件中的值后，才发送无请求体的 `GET https://api.deepseek.com/models`。预检记录只含 HTTP 状态、耗时、模型是否列出及凭据是否匹配，结果保存在本地忽略目录。得到 HTTP 200 且 `model_listed=true` 后才提交获批的真实研究。[官方模型列表接口](https://api-docs.deepseek.com/api/list-models/)

| DeepSeek HTTP 状态 | 处理 |
|---|---|
| 401 | 凭据被拒绝，停止该报告的其余模型调用，重新录入并预检 |
| 403 | 请求被拒绝，停止该报告的其余模型调用，核对账号权限和出口 |
| 402 | 账号余额不足，停止该报告的其余模型调用，交由负责人核对 |
| 422 | 核对请求参数和服务商接口契约，该节点不重试 |
| 429、5xx | 受限瞬态重试，每次尝试单独占用预算 |

没有 HTTP 响应时记录网络错误类别。运行审计保留状态码或脱敏错误码，服务商错误响应体仅在传输端丢弃。已有冻结记录继续作为原尝试的独立档案。[DeepSeek 官方错误码](https://api-docs.deepseek.com/quick_start/error_codes/)

| 变量 | 值 |
| --- | --- |
| `FRA_P3_MODEL_PROTOCOL`、`FRA_P3_MODEL_ID` | `deepseek`、`deepseek-flash` |
| `FRA_P3_MODEL_HOST`、`FRA_P3_MODEL_URL` | `api.deepseek.com`、`https://api.deepseek.com/chat/completions` |
| `FRA_P3_MODEL_KEY`、`FRA_P3_MODEL_APPROVAL` | 本地密钥和项目负责人审批引用 |
| `FRA_P3_DEEPSEEK_THINKING` | 默认 `false`；获批可设 `true`。思考过程不写入报告，输出 Token 总数仍照录 |
| `FRA_P3_MODEL_TIMEOUT`、`FRA_P3_MAX_INPUT_TOKENS`、`FRA_P3_MAX_OUTPUT_TOKENS` | 默认 12 秒、6000、750。DeepSeek 使用 `max_tokens` 指定输出上限 |
| `FRA_P3_DEEPSEEK_INPUT_MICROS_PER_MILLION`、`FRA_P3_DEEPSEEK_OUTPUT_MICROS_PER_MILLION` | 以同一获批币种的百万分之一单位填写每百万 Token 的保守单价。输入用无缓存高峰价 |
| `FRA_P3_CALL_COST_MICROS`、`FRA_P3_DAILY_COST_MICROS`、`FRA_P3_DAILY_CALLS`、`FRA_P3_DAILY_TOKENS` | 按审批填写正整数。每次预留不低于 `ceil((最大输入 × 输入费率 + 最大输出 × 输出费率) / 1000000)` |
| `FRA_P3_MODEL_ENABLED` | 上述参数和审批齐备后设 `true` |
| `FRA_P3_STRUCTURED_REPAIR_ENABLED` | 默认 `false`。批准结构化修复后才设 `true`，修复与瞬态重试共用每节点的第二次机会 |

以 2026-11-30 官方美元高峰报价为例，无缓存输入 US$0.30、输出 US$1.20／百万 Token，对应 300000、1200000。按默认 Token 上限，每次至少预留 2700 微美元。示例费率用于核算，采购和实际预留额度以获批账号为准。四个研究节点每节点最多两次尝试，重试重新预留费用。先用 1 场预算完成试点，再批准后续样本和补选。超时或没有用量的响应仍占用预留。实际账单按供应商明细窗口、缓存和计价时段核对并记录差额。[模型定价](https://api-docs.deepseek.com/quick_start/pricing/) · [接口契约](https://api-docs.deepseek.com/api/create-chat-completion/) · [JSON 模式](https://api-docs.deepseek.com/guides/json_mode/) · [思考模式](https://api-docs.deepseek.com/guides/thinking_mode/)

```bash
docker compose --profile p3 --profile p3-provider run --no-deps --rm -T \
  p3-agent python -m backend.app.p3 check-config model
docker compose --profile p3 --profile p3-provider up -d --build
```

`check-config model` 只检查协议、目的地址、授权、备有密钥和预算，返回协议信息。实际研究中 `stop` 才可提交结构化内容供可信端核验；截断和内容过滤分别记账，空 JSON、临时资源故障、超时可在原围栏和剩余预算内重试一次。正式报告使用供应商计数中的输入 Token 和完整输出 Token。真实账单与缓存拆分在获批后另取。

## 5. 提交普通研究和核验

在工作台用“普通研究赛事”选择国内常规联赛，确认状态、来源新鲜度和截止时间。选择单场研究或以具体 FRA IDs 提交批量研究。以下 API 示例使用本机已注入的 `FRA_P3_WEB_TOKEN`；`FRA_API_ROOT` 为如 `http://127.0.0.1:8000` 的本机 API 地址。

```bash
curl -fsS "${FRA_API_ROOT}/api/v1/p3/matches" \
  -H "Authorization: Bearer ${FRA_P3_WEB_TOKEN}"
curl -fsS "${FRA_API_ROOT}/api/v1/jobs" \
  -H "Authorization: Bearer ${FRA_P3_WEB_TOKEN}" \
  -H "Origin: ${FRA_P3_ORIGIN:-http://127.0.0.1:4173}" \
  -H 'Content-Type: application/json' \
  --data "{\"kind\":\"MATCH_RESEARCH\",\"match_ids\":[\"${FRA_MATCH_ID}\"],\"ai\":true,\"idempotency_key\":\"global-pilot-01\"}"
```

查看 `GET /api/v1/jobs/{id}`，用 item ID 查看 `GET /api/v1/research/runs/{identifier}`。每个不同比赛只累计一次，需真实模型提供四节点可核验的推断、报告 `COMPLETE`、B0/B1/B2 与哈希可核对，且独立实际开球晚于冻结。所有拒绝、降级、来源失联和证据不足样本继续记录。当场没有可核验的阵容推断条件时维持降级，另补选真实场次。

授权环境内可用 `fra.p3_source_attempts` 导出 provider、resource、请求时间、错误、原生 SHA-256 和 `native_issues`，用 `fra.p3_source_receipts` 核对采集与窗口，再用 `fra.p3_items`、`fra.p3_job_events`、`fra.p3_proofs`、`fra.p3_attempts` 和 `fra.p3_reports` 核对冻结、拒绝、模型用量、延迟和预算。原生合同、响应、推理过程和密钥按获批范围管理。提交复验只使用合同允许的脱敏证据、账单摘要及哈希。


## 6. 两联赛本机持续更新

`scripts/p3-live-refresh.py` 仅处理 `fra-p3-live` 本地试点项目的英超和西甲。先更新赛程和正式结果，按当前 10 天窗口重绑排名目标，再检查首轮 34 份归档报告。两次供应商请求至少间隔 7 秒。可用 `--archive-only` 只核对冻结哈希和赛后结果关联。

已部署的 macOS LaunchAgent 每 6 小时运行一次，使用 `~/Library/Application Support/FRA/p3-live-refresh` 的配置及结果台账。本机登录且 Docker 在线时执行。只在取得可核验的赛后凭证时，将实际开球写入状态目录的 `continuation/actual-kickoff-proofs.json`，以内部比赛 ID 为键，保留 `actual_kickoff`（带时区）和 `source_url`。供应商给出的计划开球仍保存在独立字段。

```bash
launchctl print "gui/$(id -u)/com.fra.p3-live.refresh"
```

### 三场复验的累计门禁

`FRA_P3_RESEARCH_BATCH` 仅供获批的限定批次使用。JSON 对象包含比赛 UUID 到固定任务键的 `jobs` 映射，以及正整数上限 `calls`、`tokens`、`cost_micros`。运行容器须装载与批准一致的完整映射。跨日累加现有 PostgreSQL 预约，每次按配置的输入输出上界预留，失败和未知用量继续占用额度。试点只在确认正式赛程与供应商许可后运行。[三场执行记录](../reports/P3_LIVE_DECEMBER_BATCH.md)
