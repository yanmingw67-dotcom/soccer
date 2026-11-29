# P0 工程架构

FRA 采用 Python 3.12 模块化单体。FastAPI 提供健康接口，SQLAlchemy 和 psycopg 管理 PostgreSQL 连接，Alembic 管理数据库版本。后续模块在 `backend/app` 下以空包占位。

| 组件 | 职责 |
| --- | --- |
| `backend/app/config` | Pydantic settings、UTC 日志、北京时间调度显示常量 |
| `backend/app/api` | 存活和数据库就绪探针 |
| `backend/app/db` | 连接池、连接预检查、事务提交与异常回滚 |
| `backend/migrations` | Alembic P0 基线 `0001_p0_baseline`，版本记录位于 `fra.alembic_version` |
| `compose.yaml` | PostgreSQL、单次迁移、API 和按需集成测试 |

配置通过环境变量注入。Compose 根据服务分别设置 `FRA_DB_HOST`、`FRA_DB_PORT`、`FRA_DB_NAME`、`FRA_DB_USER` 和 `FRA_DB_PASSWORD`。数据库名称、主机、用户名和密码为应用必填项。密码使用 `SecretStr`；数据库 URL 由组件构造。日志为 JSON，每行输出 UTC 时间、级别和固定事件码。自由格式参数、异常细节及附加字段都不进入日志。访问日志关闭，SQLAlchemy 隐藏 SQL 参数。

PostgreSQL 首次启动时，初始化账号创建数据库角色和 `fra` schema。迁移角色拥有 `fra`，API 角色只需要数据库连接权限来执行 `SELECT 1`。数据库健康检查仅在最终 PostgreSQL 服务开始监听 TCP 后通过。Compose 等待数据库健康和迁移成功后启动 API。API 与迁移使用 UID 10001，文件系统只读，丢弃 Linux capabilities。官方 PostgreSQL 镜像入口以 root 准备数据卷目录后降权，数据库进程以镜像内 `postgres` 用户运行。

存储和比较统一 UTC。PostgreSQL 服务与连接会话均设为 UTC，业务时间戳应使用携带时区的类型。调度配置及界面展示统一 `Asia/Shanghai`，时区转换规则见 [数据契约](data-contract.md)。实施取舍见 [ADR-001](decisions/ADR-001.md)。

## P1 历史数据层

P1 在 PostgreSQL 增加按数据类别隔离的标准实体、原始证据、追加修订与质量报告。受控导入容器写入 RAW 命名卷并以专用数据库角色执行批次事务。API 的历史查询使用只读角色，RLS 限定为 REAL；PIT 服务在可重读事务中过滤时间与赛程。容器健康闸检查 Alembic head 和读权限。见 [P1 数据模型](p1-data-model.md)和 [来源许可](data-sources.md)。
