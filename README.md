# Football Research Agent

FRA 是足球概率预测与持续学习系统。当前阶段为 P0，提供工程基础、健康检查、数据库迁移和数据契约。项目总纲见 [开发总纲](docs/development-plan.md)，阶段放行和验收材料见 [验收说明](docs/acceptance.md)。

## 启动

准备 Python 3.12、uv、Docker Engine 或 Docker Desktop、Docker Compose V2 或更新版本，以及空闲的本机 API 端口。Compose 使用 Linux 镜像。容器启动和本地开发测试可独立执行。

```bash
cp -n .env.example .env
chmod 600 .env
```

首次启动前，编辑 `.env`，用三个独立的随机值替换示例密码。可对每个值分别运行 `openssl rand -hex 24`。如端口 8000 已占用，修改 `FRA_API_PORT`。

```bash
docker compose up --build --wait
docker compose ps -a
curl -i http://127.0.0.1:8000/health/live
curl -i http://127.0.0.1:8000/health/ready
docker compose run --rm migrate alembic current
```

PostgreSQL 通过健康检查后，迁移容器运行 `alembic upgrade head`，随后启动 API。`migrate` 运行成功后显示 `Exited (0)`。活跃接口返回 HTTP 200 和 `{"status":"live"}`。就绪接口连接数据库并执行 `SELECT 1`，可用时返回 200 和 `{"status":"ready"}`，不可用时返回 503 和 `{"status":"not_ready"}`。API 仅绑定本机环回地址，数据库仅连接 Compose 项目网络。

```bash
docker compose restart api
docker compose logs api
docker compose stop
docker compose up --wait
docker compose down
```

命名卷 `postgres_data` 保存数据库，`stop` 或 `down` 后再次启动会复用该卷。日常停机使用 `stop` 或 `down`。带 `--volumes` 的 `down` 会删除项目数据库卷。首次建库时，官方 PostgreSQL 入口脚本使用 bootstrap 凭据初始化，并创建独立的迁移角色与 API 角色。已有卷上的密码轮换需由有权管理员在数据库中同步执行，随后更新外部环境配置并重建受影响的容器。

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
bash scripts/verify-p0-compose.sh
```

`tests/integration` 面向新建的专用数据库，会执行迁移降级和事务 DDL。请使用上述脚本隔离运行。直接执行全部 pytest 时，未启用真实 PostgreSQL 环境的集成项显示跳过；验收归类为 BLOCKED。

## 时间与资源

存储、比较和日志统一 UTC，时间戳携带时区。调度配置及界面显示采用 IANA 时区 `Asia/Shanghai`，每日 20:30 北京时间是总纲中的候选调度时间。P0 提供时区规范和验证。

部署目标是 Linux x86_64 单机 4 vCPU、8 GiB RAM、200 GB SSD。Compose 给 PostgreSQL 分配 1.5 GiB 上限，API 512 MiB，单次迁移 256 MiB；验收容器上限 512 MiB。容器日志由 Docker 轮转。总体资源规划见总纲第 12 节，实测容量由 P5 验收。
