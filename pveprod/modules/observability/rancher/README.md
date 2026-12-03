# Rancher 节点实时指标

Rancher 的 Cluster Dashboard 和 Nodes 列表通过 Metrics Server 提供实时 CPU、Memory。现有 Prometheus 负责历史采集，Grafana 提供历史曲线。不重复安装 `rancher-monitoring`，历史曲线统一使用 Grafana。

2026-11-26 现场检查发现 Kubernetes 原生 Metrics API 为 200，包含十个节点的新鲜指标。通过同一 Rancher 管理员会话访问原生代理路径仍为 200，但 Steve `/k8s/clusters/local/v1/metrics.k8s.io.nodemetrics` 为 404，schema 返回 `no such schema`。Rancher 早于 Metrics Server 启动，进程保留了缺少该资源的 schema。Rancher ServiceAccount 具有 `list nodes.metrics.k8s.io` 权限，现有 Cilium 策略无 egress 限制。

按既有 `maxSurge=1`、`maxUnavailable=0` 策略滚动刷新原 Rancher 镜像，Steve 和 schema 均恢复 200，十条 CPU/Memory 指标可读。通过用户现有 Chrome 会话在原站刷新，Nodes 表格十台节点均显示百分比。现场样本为 `cp01 15% / 51%`、`infra01 39% / 33%`。Cluster Dashboard 显示 CPU `7.11 / 56 cores`、Memory `33.94 / 122.42 GiB`。 [Nodes](https://rancher.egon.top/dashboard/c/local/explorer/node)

从现有 PVE Nginx 访问日志确认，此版本 Nodes 页面实际轮询 `/v1/metrics.k8s.io.nodes` 与 `/v1/nodes`。前者修复前存在 404，刷新后浏览器持续获取 200。通过同一管理员会话对实际页面路径和题述代理路径分别回读十台节点，样本时间持续推进。

`check-node-metrics.py` 在 `admin` 执行，已有 root 密码经 stdin 注入，cookie 仅保存在进程内并在结束时退出。默认核对 Kubernetes API、Rancher 原生代理、Steve/schema，以及十节点样本的新鲜度。`--refresh-schema` 仅在原生指标正常且 Steve/schema 同为 404 时，按既有安全滚动策略刷新 Rancher。运行证据写入 `admin:~/.local/state/cnpl/pveprod-12-rancher/node-metrics-check.json`，权限 `0600`。
