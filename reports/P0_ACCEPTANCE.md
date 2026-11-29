# FRA P0 工程验收报告

**结论**　P0-01 至 P0-06 工程自验全部 PASS，提交独立验收。当前阶段 P0，分支 `main`。

**受验提交**　报告、证据和代码位于同一个 P0 提交。运行 `git log -1 --format=%H -- reports/P0_ACCEPTANCE.md` 可取得该提交的完整哈希。提交前实测的源码树对象为 `00fb6076400d52ee42f86fbda14fc498a8626d53`，可用下文命令复核。FRA 是当前工作区下独立的 `football-research-agent` 仓库，现有 `soccer` 仓库另行保留。

**实测时间及环境**　2026-11-29 17:12–17:14，Asia/Shanghai（UTC+08:00）。宿主 macOS 26.3.1 arm64，Docker Desktop 4.82.0、Docker Engine 29.6.1（Linux arm64）、Compose v5.3.0，真实 PostgreSQL 17.12。Docker VM 报告 8 CPU、8,321,798,144 字节内存。

**工具及依赖**　CPython 3.12.14、uv 0.12.18、FastAPI 0.165.0、Pydantic 2.14.4、pydantic-settings 2.16.3、SQLAlchemy 2.1.9、psycopg 3.3.9、Alembic 1.20.1、Uvicorn 0.55.0；pytest 9.2.0、Ruff 0.17.6、mypy 2.4.1。完整 Python 依赖见 `uv.lock` 与宿主输出。

## 验收矩阵

| ID | 验收要求 | 实际命令、结果与证据 | 状态 |
| --- | --- | --- | --- |
| P0-01 | 独立仓库，规定目录和文档齐备，保留总纲 | `git status --short --branch`、`git diff --cached --stat`、`test -f …`、`cmp <原附件> docs/development-plan.md` 均退出 0；`cmp` 确认附件与仓库文件逐字节一致。原 `soccer` 工作树干净。[宿主输出](P0_HOST_OUTPUT.txt) | PASS |
| P0-02 | 锁定依赖，环境变量配置，示例环境文件，无真实密钥提交，数据库端口不对外 | `uv lock --check`、`uv sync --locked --python 3.12.14`、`git check-ignore …`、`git ls-files …`、`dc config --quiet` 和容器端口检查退出 0；轨迹仅跟踪 `.env.example`，PostgreSQL 主机端口映射为 `{}`。[宿主输出](P0_HOST_OUTPUT.txt) · [Compose 输出](P0_COMPOSE_OUTPUT.txt) | PASS |
| P0-03 | 真实空 PostgreSQL 迁移至 head，就绪可用时 200、数据库不可用时 503 | `dc run --rm -T verify` 退出 0，空 schema 升级至 head、重复升级及降级回 base 均验证；`dc run --rm -T migrate alembic current` 退出 0，输出 `0001_p0_baseline (head)`。实际停止 PostgreSQL 后，HTTP 验证确认 live 200、ready 503；恢复后 ready 200。[Compose 输出](P0_COMPOSE_OUTPUT.txt) | PASS |
| P0-04 | 单元和集成测试独立，CI 配置运行 lint、typecheck、pytest，提供测试离线路径 | `uv run --offline --locked ruff check .`、`uv run --offline --locked mypy`、`uv run --offline --locked pytest -v tests/unit`、`bash scripts/verify-p0-compose.sh` 均退出 0。单元、集成分别通过 7 和 4 项。已配置 [GitHub Actions](../.github/workflows/ci.yml)；本次在本机执行作业所调用的检查，GitHub 托管运行记为 NOT_RUN。[宿主输出](P0_HOST_OUTPUT.txt) · [Compose 输出](P0_COMPOSE_OUTPUT.txt) | PASS |
| P0-05 | Docker 正常启动及重启，记录停止、持久化、时区及资源 | Compose `up --wait`、`restart api`、`stop postgres`、恢复及 `down` 后重新创建均退出 0。重建前后 PostgreSQL 集群标识一致，迁移版本保留；服务器会话 `UTC`、API UID 10001、数据库进程 UID 999。[操作文档](../README.md) · [Compose 输出](P0_COMPOSE_OUTPUT.txt) | PASS |
| P0-06 | 提交 P0 报告和实际执行材料，完成后停止在 P0 | 按 [总纲](../docs/development-plan.md)第 9 节核对全部六项。提交材料含本报告、宿主及 Compose 实际输出。代码差异检查退出 0；后续业务模块仅为空包，等待独立验收与明确授权。[宿主输出](P0_HOST_OUTPUT.txt) · [Compose 输出](P0_COMPOSE_OUTPUT.txt) | PASS |

`dc` 为脚本对隔离 Compose 项目的命令封装，输出中保留子命令和对应退出码。两个输出文件保留实测命令和输出，去除了控制台行末空白。

## 实际测试与变更

| 测试 | 总数 | 通过 | 失败 | 跳过 |
| --- | ---: | ---: | ---: | ---: |
| 离线单元 | 7 | 7 | 0 | 0 |
| 真实 PostgreSQL 集成 | 4 | 4 | 0 | 0 |
| 正式执行合计 | 11 | 11 | 0 | 0 |

另在宿主未配置专用测试库时运行集成入口，4 项按预期显示 `BLOCKED` 原因并跳过。同一批集成测试的验收证据来自启用真实 PostgreSQL 的独立 Compose 运行。真实赛事数据 0 条，无数据来源或赛事 cutoff；事务测试使用临时合成整数行，真实数据库集成独立验证。无外部数据 API、LLM 或模型调用。

受验源码快照新增 49 个文件、1823 行。新增 Python/FastAPI 骨架、Pydantic 配置和 JSON 日志、数据库事务、Alembic 基线，配置 Compose 中 API、迁移、PostgreSQL 和测试角色，提供锁定依赖与 CI，以及按阶段验收和 PIT 规则组织的文档与测试。报告和两份命令输出随同提交。PostgreSQL 选择 17 系列并固定实测镜像摘要，迁移使用专用 schema 和角色。保留原总纲的验收条款。

资源记录为 Docker VM 容量与配置上限。PostgreSQL 上限 1.5 GiB，API 和测试服务各 512 MiB、迁移 256 MiB。目标 Linux x86_64 主机与生产负载实测为 NOT_RUN。官方 PostgreSQL 容器入口以 root 初始化目录后降权，实测数据库服务和 API 均以非 root UID 运行。

首次验证脚本在 API 重启后仍查询旧的临时端口，导致该次重启探针退出 1。随后确认容器健康且主机端口重新分配，修复脚本以刷新端口并重跑全流程。最终复测的 API 重启探针在监听就绪后收到 HTTP 200，数据库停机和恢复、容器重建以及卷留存也通过。测试栈及专用测试卷于本轮成功后清理。

## 复现与提交核对

```bash
uv sync --locked --python 3.12.14
uv run --offline --locked ruff check .
uv run --offline --locked mypy
uv run --offline --locked pytest -v tests/unit
bash scripts/verify-p0-compose.sh
```

```bash
git status --short --branch
git log -1 --format=%H -- reports/P0_ACCEPTANCE.md
git show --stat --oneline HEAD
git ls-tree HEAD | awk -F '\t' '$2 != "reports"' | git mktree
```

[宿主输出](P0_HOST_OUTPUT.txt)记录提交前的 `git status` 与代码统计，`git mktree` 命令从最终提交复核受验源码树。P0 交独立验收，下一阶段开发等待用户明确授权。
