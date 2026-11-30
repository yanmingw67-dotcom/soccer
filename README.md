# Football Research Agent

FRA 是足球概率预测与持续学习系统。当前阶段为 P1，提供历史 CSV 导入、数据溯源、质量查询和 PIT 数据读取。项目总纲见 [开发总纲](docs/development-plan.md)，阶段放行和验收材料见 [验收说明](docs/acceptance.md)。

## 启动

准备 Python 3.12、uv、Docker Engine 或 Docker Desktop、Docker Compose V2 或更新版本，以及空闲的本机 API 端口。Compose 使用 Linux 镜像。容器启动和本地开发测试可独立执行。

```bash
cp -n .env.example .env
chmod 600 .env
```

首次启动前，编辑 `.env`，用四个独立的随机值替换示例密码。可对每个值分别运行 `openssl rand -hex 24`。如端口 8000 已占用，修改 `FRA_API_PORT`。

```bash
docker compose up --build --wait
docker compose ps -a
curl -i http://127.0.0.1:8000/health/live
curl -i http://127.0.0.1:8000/health/ready
docker compose run --rm migrate alembic current
```

PostgreSQL 通过健康检查后，迁移容器运行 `alembic upgrade head`，随后启动 API。`migrate` 运行成功后显示 `Exited (0)`。活跃接口返回 HTTP 200 和 `{"status":"live"}`。就绪接口连接数据库并执行 当前 Alembic head 和必需的读权限，就绪时返回 200 和 `{"status":"ready"}`，不可用时返回 503 和 `{"status":"not_ready"}`。API 仅绑定本机环回地址，数据库仅连接 Compose 项目网络。

```bash
docker compose restart api
docker compose logs api
docker compose stop
docker compose up --wait
docker compose down
```

命名卷 `postgres_data` 保存数据库，`stop` 或 `down` 后再次启动会复用该卷。日常停机使用 `stop` 或 `down`。带 `--volumes` 的 `down` 会删除项目数据库卷。首次建库时，官方 PostgreSQL 入口脚本使用 bootstrap 凭据初始化，并创建独立的迁移、导入与 API 角色。已有卷上的密码轮换需由有权管理员在数据库中同步执行，随后更新外部环境配置并重建受影响的容器。

## 测试

首次安装锁定依赖需要访问软件包索引或本地缓存。安装完成后，下列检查以离线模式执行。

```bash
uv sync --locked
uv run --offline --locked ruff check .
uv run --offline --locked mypy
uv run --offline --locked pytest tests/unit
```

真实 PostgreSQL 集成和 Compose 启停验证使用独立的临时项目、数据库卷、随机凭据和 API 端口。脚本会删除本次生成的验证卷。需要 Bash、curl、OpenSSL 和可用的 Docker。首次构建需要基础镜像和锁定依赖。

```bash
bash scripts/verify-p1-compose.sh
bash scripts/verify-p0-volume-upgrade.sh
```

`tests/integration` 面向新建的专用数据库，会执行迁移降级和事务 DDL。请使用上述脚本隔离运行。直接执行全部 pytest 时，未启用真实 PostgreSQL 环境的集成项显示跳过；验收归类为 BLOCKED。

## 时间与资源

存储、比较和日志统一 UTC，时间戳携带时区。调度配置及界面显示采用 IANA 时区 `Asia/Shanghai`，每日 20:30 北京时间是总纲中的候选调度时间。P1 在导入、版本选择和测试中执行时区规则。

部署目标是 Linux x86_64 单机 4 vCPU、8 GiB RAM、200 GB SSD。Compose 给 PostgreSQL 分配 1.5 GiB 上限，API 512 MiB，单次迁移 256 MiB；验收容器上限 512 MiB。容器日志由 Docker 轮转。总体资源规划见总纲第 12 节，实测容量由 P5 验收。

## P0 已有 PostgreSQL 卷升级到 P1

先备份 PostgreSQL，并在已有 `.env` 中新增独立随机的 `FRA_IMPORT_PASSWORD`。沿用原 Compose 项目名和 PostgreSQL 卷。空卷会在首次启动初始化导入角色；P0 旧卷需要以下受控步骤。

```bash
docker compose up -d --wait postgres
docker compose exec -T postgres sh /opt/fra/provision-importer.sh
docker compose up --build --wait
docker compose run --rm migrate alembic current
```

P1-R1 head 为 `0003_p1_evidence`。已在 P1 的卷可直接升级。启动后检查 `/health/ready`。保存新产生的 `raw_data` 卷和 PostgreSQL 卷，备份时确保数据库引用的 RAW 对象包含在备份中。P0 旧卷升级沿用原卷，勿执行删除卷命令。

## P1 历史来源与导入

日常导入离线。将已批准源的文件与 manifest 放在 `FRA_INPUT_DIR` 下（默认为 `./data/p1`）。配套来源注册文件应说明使用授权、适用类别与验证时间。以受控 manifest 更新别名审核及映射版本，保留审核者、授权证据与有效期。命令默认读取 REAL。

```bash
docker compose run --rm importer source-register --source /input/openfootball.json
docker compose run --rm importer source-inspect --source-key openfootball
docker compose run --rm importer import --manifest /input/2023-24.manifest.json \
  --file /input/2023-24.csv --upstream /input/2023-24.json
docker compose run --rm importer quality-report --source-key openfootball
docker compose run --rm importer match-inspect --match-id "$MATCH_ID"
docker compose run --rm importer pit-inspect --match-id "$MATCH_ID" \
  --cutoff "$CUTOFF_ISO8601" --competition epl --policy-version p1-strict-v1
```

应用还提供只读 `GET /api/v1/data-sources`、`/api/v1/data-quality`、`/api/v1/matches`、`/api/v1/matches/{id}`。分页参数为 `limit`（1–100）和 `offset`，赛事可按 `league`、`season`、`status` 筛选。详情返回赛程、比分版本和来源哈希。P2 消费入口为 `backend.app.features.pit.inspect_pit`。

### 复验本次真实数据

确认 [OpenFootball 许可及来源说明](docs/data-sources.md) 后，以下命令从公开 Git 仓库正常读取固定快照。ZIP 或已授权提供的原版文件也可使用，哈希须一致。Docker 复验使用新的项目名，保留既有数据卷。

```bash
mkdir -p data/p1
git clone https://github.com/openfootball/football.json.git data/p1/openfootball
pin=e6744429ee395bc86f247348c6184bb08d4eb361
git -C data/p1/openfootball show "${pin}:2023-24/en.1.json" > data/p1/2023-24.json
git -C data/p1/openfootball show "${pin}:2024-25/en.1.json" > data/p1/2024-25.json
date -u '+%Y-%m-%dT%H:%M:%SZ' > data/p1/observed-at
bash scripts/verify-p1-real.sh data/p1 .env fra-p1-recheck
bash scripts/verify-p1-real-pit.sh data/p1 .env fra-p1-recheck
docker compose --project-name fra-p1-recheck stop
```

`observed-at` 必须使用复验者实际完成获取的时间。D+2 是本次已批准且仅用于逐行核实子集的可选口径。历史档案、自动样本核验出的数据库 ID 与复验时点关联，比较来源 ID、哈希、比分及时间证据即可复核。

### P1-R1 历史证据

升级到 `0003_p1_evidence` 后，审阅过的证据由受控导入角色补录。模板含固定来源及许可证、原始行哈希、比赛值、证据种类和复核说明。补录以数据库时钟记录实际观测时间。可同时读取四类独立覆盖统计和单场证据。

```bash
docker compose run --rm importer evidence-import --packet /input/r1/evidence-packet.json
docker compose run --rm importer evidence-coverage --competition epl
docker compose run --rm importer evidence-inspect --match-id "$MATCH_ID"
```

来源归档、证据生成、追加规则和真实数据验证见 [P1-R1 证据说明](docs/p1-r1-evidence.md)。

## P2 统计研究复现

P2 提供 B0 独立 Poisson、B1 时间加权攻防 Poisson 和 B2 Dixon–Coles。
CLI 默认使用 REAL 和严格 PIT。模型、概率和评价写入 PostgreSQL 研究表，完整输入和
JSON 参数按 SHA-256 冻结。训练凭据不能读取赛果标签表，评价发生在预测写入之后。
只读查询位于 `/api/v1/research/{models,predictions,backtests}`，支持 `limit` 和
`offset`。计分及训练均在 CLI 中执行。

### 开库和升级

从新库开始时，在私有 env 文件中设置 `.env.example` 列出的互不相同的密码，再执行
`docker compose --env-file "$FRA_ENV" up -d --build --wait api`。准备 P1 的两个赛季并按
上文的 P1 和 P1-R1 步骤导入。沿用 P1-R1 卷时，设 `FRA_PROJECT` 为原 Compose 项目名，
保留原 bootstrap、migrator、API 和 importer 密码，在 env 文件中增加 P2 角色密码。
升级前捕获指纹，重建 Compose 服务配置后配置角色并迁移。该过程复用物理数据卷。

```bash
export FRA_PROJECT=fra-p1-real-final
export FRA_ENV="$PWD/data/p2/runtime.env"
export FRA_API_PORT=0
dc() { docker compose --project-name "$FRA_PROJECT" --env-file "$FRA_ENV" "$@"; }
dc up -d --wait postgres
dc exec -T postgres psql -X -U fra_bootstrap -d fra -At -v ON_ERROR_STOP=1 \
  < scripts/p2-legacy-fingerprint.sql > data/p2/legacy-before.txt
dc exec -T postgres sh /opt/fra/provision-p2.sh
dc build migrate
dc run --no-deps --rm -T migrate
dc exec -T postgres psql -X -U fra_bootstrap -d fra -At -v ON_ERROR_STOP=1 \
  < scripts/p2-legacy-fingerprint.sql > data/p2/legacy-after.txt
diff <(tail -n +2 data/p2/legacy-before.txt) <(tail -n +2 data/p2/legacy-after.txt)
dc up -d --wait api
```

### 复核源证据并导入扩展数据

归档训练运行使用已提交的最小公开事件收据。重放事件时，将收据登记中的七个归档 URI
以原文件名下载到 `data/p2/archives`，并运行下列命令对照。完整归档、球队赛季数据、
数据库备份和 env 文件保存在本地。`scripts/p2_football_txt.py` 记录四个公开仓库的
锁定提交及本地位置。为复现请准备那些锁定的 Git 对象和 P1 的
`data/p1/openfootball`。

```bash
python3.12 scripts/p2_receipts.py --archives data/p2/archives > data/p2/replayed-receipts.json
cmp docs/sources/p2-public-push-receipts.json data/p2/replayed-receipts.json
uv sync --locked
uv run --locked python -m scripts.p2_openfootball data/p1/openfootball data/p2/expansion \
  --matrix-only > data/p2/json-matrix-before-import.json
uv run --locked python -m scripts.p2_openfootball data/p1/openfootball data/p2/expansion \
  > data/p2/json-matrix.json
uv run --locked python -m scripts.p2_football_txt data/p2/text --matrix-only \
  > data/p2/text-matrix-before-import.json
uv run --locked python -m scripts.p2_football_txt data/p2/text > data/p2/text-matrix.json
cp docs/sources/openfootball-p2.json data/p2/
export FRA_INPUT_DIR="$PWD/data/p2"
dc build importer
dc run --rm --no-deps -T --entrypoint python importer -m backend.app.ingest.p2_bulk \
  /input/expansion --source /input/openfootball-p2.json > data/p2/import-results.jsonl
for source in england espana italy europe; do
  dc run --rm --no-deps -T --entrypoint python importer -m backend.app.ingest.p2_bulk \
    "/input/text/$source" --source "/input/text/$source/source.json"
done > data/p2/import-text-results.jsonl
dc run --no-deps --rm -T research data-coverage > data/p2/coverage.json
```

### P2-R1 回放、单场预测及评分

从已升级的研究卷复跑时保留原 manifest 的评价时点。新装库的 UUID 和实际观察时间会改变，
应复制 manifest 并填写真实导入后的评价时点，从而生成单独版本。发布的旧评分快照仍可
按 ID 读回。新评分读取冻结网格及其历史尾部契约，写入独立评价记录。

定时或人工回放由可信主机运行脚本。三个容器分别使用只读资料角色、预测角色和评分角色。
脚本在私有临时目录传递 JSONL，预测容器只取得白名单输入和不可变证据引用，在数据库中仅可读取快照 ID、命名空间和哈希。预测容器通过独立内部网络连接 PostgreSQL，可信历史 API 位于另一个网络。评分容器在
预测阶段全部退出成功后启动，并从数据库读回冻结的概率。

```bash
export FRA_CODE="$(git rev-parse HEAD)"
export FRA_RUNTIME_IMAGE="fra-p2-r1:${FRA_CODE:0:12}"
dc build research
bash scripts/p2-r1-backtest.sh p2-baseline-manifest.json "$FRA_CODE" > data/p2/backtest-epl-r1.json
bash scripts/p2-r1-backtest.sh p2-bundesliga-manifest.json "$FRA_CODE" > data/p2/backtest-de-r1.json
```

单场预测先生成同一白名单格式的安全输入，可将 `prepare` 的 `--mode` 设为 `LIVE`
以执行实时观察时点门禁。英超 D+2 仅用于原批准的历史范围。将回测样本或可信研究接口
中的已知 ID 赋给对应变量。

```bash
receipts=/research-docs/sources/p2-public-push-receipts.json
dc run --no-deps --rm -T research prepare --competition epl --match-id "$MATCH_ID"   --cutoff "$CUTOFF" --receipts "$receipts" > data/p2/safe-input.json
dc run --no-deps --rm -T predictor model-train --family B1 --seed 72189   --code-commit "$FRA_CODE" < data/p2/safe-input.json
dc run --no-deps --rm -T predictor predict --family B1 --seed 72189   --code-commit "$FRA_CODE" < data/p2/safe-input.json
dc run --no-deps --rm -T evaluator evaluate --id "$PREDICTION_ID"   --as-of "$LABEL_AS_OF" --code-commit "$FRA_CODE"
dc run --no-deps --rm -T research evaluation-inspect --id "$EVALUATION_ID"
dc run --no-deps --rm -T research model-inspect --id "$MODEL_ID"
dc run --no-deps --rm -T research prediction-inspect --id "$PREDICTION_ID"
dc run --no-deps --rm -T research backtest-inspect --id "$RUN_ID"
uv run --offline --locked pytest tests/unit -v
bash scripts/verify-p1-compose.sh
bash scripts/verify-p0-volume-upgrade.sh
```

原验收材料见 [P2 验收](reports/P2_ACCEPTANCE.md)、[数据覆盖](reports/P2_DATA_COVERAGE.md)
及 [真实回测](reports/P2_BACKTEST.md)。整改范围、复跑比较与证据见
[P2-R1 验收](reports/P2_R1_ACCEPTANCE.md)。

## P3 中文研究工作台

复制 .env.example 为本地 .env，生成独立随机密码和至少 32 字符的工作台令牌，并将 FRA_P3_CODE_COMMIT 设为当前 Git Commit。保持来源和 Provider 开关关闭即可完成本地复现。启动后访问 http://127.0.0.1:4173 并输入本地令牌。

```bash
docker compose --profile p3 up -d --build
npm --prefix frontend ci
npm --prefix frontend run dev
```

API 更换宿主机端口时，设置 FRA_API_TARGET。停止时中断 Vite 并运行 docker compose --profile p3 --profile p3-provider stop。默认 API 绑定宿主机环回地址。

### 升级 P2-R1 保留卷

备份原数据库和数据卷，保持原项目及基础角色密码。在原项目 .env 填写 P3 角色密码，重建 PostgreSQL 容器加载新脚本和环境，再配置附加角色并执行追加迁移。

```bash
docker compose up -d --wait postgres
docker compose exec -T postgres sh /opt/fra/provision-p3.sh
docker compose build migrate
docker compose run --rm -T migrate alembic upgrade head
docker compose --profile p3 up -d --build
```

运行 scripts/verify-p2-volume-p3.sh 并传入 PostgreSQL 源容器名，可在 0007 数据库副本上校验迁移和冻结记录指纹。

### 接入数据和运行研究

用可信角色登记授权来源。竞彩及 P3 赛事观测使用归一化 JSON，字段见 backend/app/p3/sources.py。运营命令如下，文件在可信进程中读取。

```bash
python -m backend.app.p3 register SOURCE LOTTERY APPROVAL_REF
python -m backend.app.p3 import SOURCE FILE
python -m backend.app.p3 probe SOURCE
```

全球新赛事实体和历史样本继续通过 P1 来源契约导入。P3 FIXTURE 和 RESULT 关联已验证的内部赛事 UUID。真实采集经授权并验证归一化 HTTPS 源后启用。默认候选日程为北京时间 20:30，研究未来 24 小时已确认开售的目标，默认关闭。真实 Provider 配置须包含批准记录、HTTPS 域名和 API 地址、模型、密钥及已获批额度。完成后启动 p3-provider profile 中的出口中继。认证和权限详见 [P3 架构](docs/p3-architecture.md)。

### 复现验收

```bash
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend exec -- playwright install chromium
uv run --offline --locked ruff check .
uv run --offline --locked mypy
uv run --offline --locked pytest tests/unit
bash scripts/verify-p1-compose.sh
bash scripts/verify-p0-volume-upgrade.sh
bash scripts/verify-p3.sh
```

P3 脚本为浏览器和 PostgreSQL 测试创建独立项目和临时登录。安装依赖和浏览器后可离线运行。设置 FRA_P3_EVIDENCE_DIR 可保留截图和 TEST 审计。

### P3-R1 外部赛程与多源采集

供应商按授权范围输出归一化数据包。全球赛程包使用来源赛事、联赛、赛季和球队 ID，交由可信桥接器追加到 P1 正式赛程与赛果。开售清单和结构化因子按各自来源配置全量或增量接入。部署所需登记、挂载、凭据和命令见 [P3-R1 多源接入方案](docs/sources/p3-r1-integration.md)。

在有 PostgreSQL、已安装依赖和 Chromium 的环境中运行以下命令，可重建 TEST 生命周期、D03 歧义、Agent 分析及浏览器证据。

```bash
FRA_P3_EVIDENCE_DIR=/tmp/fra-r1-evidence bash scripts/verify-p3.sh
```
