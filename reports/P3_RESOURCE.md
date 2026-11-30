# P3 资源消耗

本机 Docker VM 可见 8 CPU 和约 7.75 GiB 内存，4C8G 为后续部署目标。以下为一次本地 TEST 场景的采样。

- PostgreSQL 17.12 (Debian 17.12-1.pgdg12+1)。测试库占 12,236,467 字节。
- 工作台测试 API、可信处理、模型和 Agent 的宿主机测试进程峰值 RSS 为 183,280 KiB。
- 浏览器审计集中在 2 个 TEST 目标，冻结 3 个版本，记录 12 次 FakeProvider 尝试。三份报告各包含 4 个检查点。Provider 方法累计测时 0 ms，毫秒取整。
- 停机恢复后采样了测试 PostgreSQL、Agent 与预测容器。业务压力未持续施加，采样用于环境记录。

| 容器 | CPU | 内存与上限 |
| --- | --- | --- |
| p3-agent-1 | 0.22% | 137.8MiB / 512MiB |
| p3-predictor-1 | 0.21% | 113MiB / 768MiB |
| postgres-1 | 0.65% | 25.23MiB / 1.5GiB |

队列默认 200 项、训练串行、图内 Provider 并发 2。各项限额为工程配置。真实 Provider 的 Token、调用延迟和费用无实测，支出验收 BLOCKED。P5 正式负载验收待后续授权。

[进程和数据库采样](p3-audit/test-process.json) · [容器采样](p3-audit/test-containers.jsonl) · [TEST 运行记录](p3-audit/test-runs.jsonl)
