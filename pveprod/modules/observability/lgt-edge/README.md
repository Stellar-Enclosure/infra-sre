# 第 12 步. Loki、Tempo、Grafana 与内部入口

从 `admin` 的登记集群执行。`stage-backends` 检查 Harbor OCI 摘要、Chart 包摘要、唯一运营镜像和受限调度，传入 `deploy` 才安装。后端依赖基础网络策略、CA、独立 RGW 身份、三张 RBD 卷和 Prometheus。Grafana 管理身份由 `stage-backends` 生成并保存在 admin 的私有目录中。

```bash
./stage-backends deploy
./stage-edge
python3 gateway.py routes
python3 gateway.py expand
```

`gateway.py expand` 先验证实际客户端地址处理，逐条为 11 个既有 HTTPS 域名挂载拒绝规则。源地址扩展只在现有 Gateway VIP 和 TCP 443 生效。来自新增源地址的旧域名访问须逐台返回 403。验证失败时脚本回滚源地址范围和新增策略。运行 `pveprod/ansible/playbooks/k8s-access-dns.yml` 时会再次检查入口边界，再发布精确 A 记录。旧域名路径、Gateway 或 Ingress 归属变更时，先复核 companion 路由与源地址策略。

- 管理入口均为根路径，使用内部 CA。Grafana 数据源和 7 组仪表盘均由文件预配置。
- 集群外 Alloy 使用 `https://ingest.k8s.internal.egon.top/prometheus/api/v1/write` 和 `https://ingest.k8s.internal.egon.top/loki/api/v1/push`。每台主机使用自身绑定的受控凭据。
- 集群内 Alloy 使用 `loki.observability.svc.cluster.local:3100` 写日志，集群级 Alloy 使用 `tempo.observability.svc.cluster.local:4317` 上报 OTLP gRPC。Tempo 本地 WAL 和生成器 WAL 位于 1 GiB RBD 卷。
- `verify-backends.py` 检查实际 Grafana 对三个数据源的访问、7 组仪表盘和关联配置。可选 `--synthetic` 在 admin 已建立 `svc/tempo 14318:4318` 端口转发后验证隔离的日志、链路与指标样本。
- 若需停用新增来源，运行 `python3 gateway.py close-ingest-sources` 恢复既有 Gateway 来源范围，再用 Ansible 移除或重新发布 Ingest DNS。后端 Helm 回退沿用已绑定 RBD 卷和专属 RGW bucket。

## 大盘发布与实查询核验

`stage12-overview` 是平台健康、按环境分级告警、回执发送与备份状态的主入口。六套专业大盘使用命名空间、节点和服务对象筛选，默认 All。容量与 SLO 面板标出规则使用的参考线。Demo SLO 的请求量和告警窗口独立展示，低于最小请求量时仍可查看 RED 原始信号。

在 `admin` 按顺序验证并发布。`preflight` 校验锁定制品和部署清单。`deploy-grafana` 部署截图服务、Grafana 锁定 Chart 和文件大盘。完整后端重建沿用 `deploy`。发布前由运维保存 Helm revision 和 `stage12-grafana-dashboards` ConfigMap。

```bash
./stage-backends preflight
./stage-backends deploy-grafana
python3 -B verify-backends.py
python3 -B check-dashboards.py --match-source
python3 -B test-check-dashboards.py
```

`check-dashboards.py` 经 Grafana 实际读取预配置大盘和 Prometheus 数据源。校验覆盖全部大盘、所有查询、All 以及实际的 prod/test、节点、队列等代表性筛选。变量和 `$__rate_interval` 按真实 scrape 基线展开，未知宏和数据源引用会失败。`--match-source` 同时核对 Row、变量定义、查询、阈值、链接与 Exemplar。`--all-only` 用于发布中的快速定向检查，完整验收执行缺省的全部筛选。

常态指标要求有有限样本，关键采集源必须满足身份数量和新鲜度。异常告警与查询错误表只在对应状态为零且源指标新鲜时接受空表，输出 `expected-empty`。分位数或平均延迟仅在新鲜请求计数证实零流量时输出 `idle`，并报告过去 24 小时的正样本数量；正流量下缺少延迟或关键指标缺样本使检查失败。Grafana 保留真实的“无样本”显示。发布验收还需对有流量窗口执行查询，并验证 Exemplar 的 trace ID 可从 Tempo 读回。

CNPG 连接和复制记录规则使用固定的 `cnpg-pgsql` 主库只读数据源，错误明细使用每 Pod 原生 exporter。KSM 面板通过记录规则恢复原始工作负载命名空间。Redis 使用 `job="redis"` 的既有只读观察器，RabbitMQ 队列消费者/投递/ACK 使用有界 detailed families，broker 发布速率明确标注其汇总口径。活跃告警持续时间从条件开始满足时计算，包含 Pending；Alertmanager 的抑制和通知状态通过面板链接查看。自愈回执直接进入 Alertmanager，概览使用实际通知请求计数和执行器审计入口。

## PNG 截图导出

Grafana 13 通过独立的 Image Renderer 服务生成 PNG。服务使用 Harbor 锁定镜像和集群内部的 ClusterIP，应用流量由 Cilium 策略限定在 Grafana 与 Renderer 之间。两端从同一个 Kubernetes Secret 读取令牌，`stage-backends` 从 admin 的受保护文件同步该 Secret。Grafana 的 HTTP 渲染请求并发上限为 1。

登录 Grafana 后，打开大盘的 **Export → Export as image**，或在单个面板的 **Share link** 中选择 **Generate image**。发布验收应实际下载 PNG，确认图像包含所选面板的数据。 [Grafana 图片导出文档](https://grafana.com/docs/grafana/latest/visualizations/dashboards/share-dashboards-panels/)

现网 Grafana release 从 revision 3 升至 4，Renderer v5.12.12 已就绪。发布前的 Helm 值、大盘快照和网络策略保存在 admin 的 `~/.local/state/cnpl/pveprod-12-grafana-renderer/rollback.ctkJImD5/`。经生产 HTTPS 入口实测，Kubernetes Ready 面板导出 1200×600 PNG，平台总览导出 1440×900 PNG，Renderer 拒绝未携带令牌的请求。三个数据源健康，7 套大盘的 600 条展开查询校验零失败。
