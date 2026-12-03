# 06 集群外基础服务配置规范（已与 05 合并实施）

[整体部署顺序](../../README.md) · [合并实施主线（05–06）](provisioning.md) · [下一步，十节点基线](../kubernetes/README.md)

**实施说明：** 为避免“先在 05 建全部空机、再到 06 部署服务、又回 05 切换客户端”的反复折返，原 05 与 06 的执行顺序已统一合并至 [05–06 合并实施路线](provisioning.md) 按单元一次闭环推进（含每台/每项服务的独立记录归档）。本页保留各集群外基础服务的技术规范、GitLab CE 裁剪参数与服务总验收要求，不再单独维护一套相冲突的执行顺序。[依赖与控制权](../../bootstrap/README.md) · [安全架构](../security-dr/README.md)

## 各服务配置规范

1. **内网 DNS 与时间服务（`dns` VM，`172.22.92.11`）**
   - `dns_server` 建立内部权威解析，内部根域沿用 `internal.egon.top`，分别使用 `mgmt`、`k8s`、`svc` 子域，按本次私网地址登记节点与基础服务；外部转发使用可达上游，不指回自身 `172.22.92.11`。
   - `ntp_server` 配置真实上游并向 `172.22.92.0/24` 开放服务端同步；`dns` 本身始终排除 `ntp_client`，不将自身当时间上游。
   - 第 08 步启用文件与对象服务时，再将 NFS（`172.22.92.106`）、SMB（`172.22.92.108`）、S3（`172.22.92.107`）写入同一 PVE DNS 视图，避免整区覆盖影响公网 `egon.top` 的其他记录。VPN 管理端需要使用集中解析时，按步骤 02 增加到内网 DNS 的单主机路由和 DNS 放行。
2. **内部 CA 与信任链（`pki_service` / `trust_client`）**
   - 建立内部 CA、签发与续期流程；根私钥离线或受控保存，各服务叶私钥分别生成，只向客户端分发公开根证书并实测 TLS 校验，在 `admin` 保留独立恢复材料。
3. **DNF/RPM 与 Nexus 仓库（`nexus` VM，`172.22.92.14`）**
   - 先交付 DNF/RPM 供应，再部署 Nexus 语言依赖（Maven/npm/PyPI 等）与制品仓库；首次物料来自已校验种子或可达受信任上游，随后固定版本、签名与摘要，持久数据使用已批准本地存储。
4. **Harbor OCI 仓库（`harbor` VM，`172.22.92.12`）**
   - 07-04 开始追加 Helm Chart 的 OCI 项目与发布/读取身份，验证 Chart 推拉、依赖镜像、CA 信任及备份，后续 Java/SPA Chart 复用该能力。Chart 的实际版本、摘要、values 与升级记录随 [07-04 工具准备](../kubernetes/README.md#helm-工具物料与升级)交付。
   - 部署锁定版本的 Harbor、项目隔离与最小权限发布/拉取身份，准备后续 containerd 与 Kubernetes 所需基础镜像；启动物料来自种子或已批准上游。
5. **GitLab CE（`gitlab` VM，`172.22.92.13`）**
   - 安装锁定版本的 GitLab CE Linux RPM，按[下文配置](#gitlab-ce-组件与内存配置)关闭重复服务并限制 Puma worker，建立配置仓库、受保护分支及权限；验证从 `admin` 的读写与发布路径，内置/初始管理员账号使用[默认初始口令](../../README.md#初始管理员口令)。
6. **备份与恢复演练**
   - 为 DNS、CA、Nexus、Harbor 与 GitLab 建立备份、保留策略与恢复记录，将加密备份复制到当前 PVE 主机故障域之外，完成一次隔离恢复校验。

基础服务使用集群外 VM 的本地存储，恢复工具可在 Kubernetes 与 Ceph 停止时使用。当前首批只有一个 `dns` 角色，第二 DNS 与独立备份目标按可用性和容量规划落实。[网络与 DNS 职责](../host-network/README.md) · [存储与备份](../storage-data/README.md)

## GitLab CE 组件与内存配置

生产交付已选定 **GitLab CE + GitLab CI + Harbor + Nexus + Argo CD**。GitLab CE 位于 `172.22.92.13`，提供源码、MR 和 CI 编排。Harbor 提供唯一的 OCI 镜像入口，Nexus 提供约定格式的软件依赖代理与制品发布，第 12 步统一运行 Prometheus/Grafana/Alertmanager。端点与发布链路见[步骤 11](../delivery/README.md)。

以下配置适用于 GitLab CE Linux package，安装或升级前核对实际 RPM 版本及其配置模板。当前 GitLab 的内置 Grafana 已在 16.3 移除，现代版本的 `gitlab.rb` 使用下列有效项。遗留配置中的 `grafana[...]` 按升级说明清理。[GitLab 16 升级说明](https://docs.gitlab.com/update/versions/gitlab_16_changes/)

**位置为 gitlab VM，root。** 先用 `rpm -q gitlab-ce` 记录版本，将现有 `/etc/gitlab/gitlab.rb` 备份到带时间戳的受限目录，再在原文件中合并这些设置。每项以一处有效赋值维护，现有域名、TLS、存储、邮件和数据库参数按已交付配置保留。

```ruby
# /etc/gitlab/gitlab.rb 的组件与容量设置
prometheus['enable'] = false
alertmanager['enable'] = false

registry['enable'] = false
gitlab_rails['registry_enabled'] = false

# 当前 gitlab VM 为 8 vCPU / 16 GiB，起步使用两个 worker。
puma['worker_processes'] = 2
```

内置 Prometheus 和 Alertmanager 关闭后，GitLab exporter 及实际启用服务的指标端点由第 12 步部署在本机的 Grafana Alloy 采集，再发送到集中 Prometheus。若已有 `prometheus_monitoring['enable'] = false` 这样的整组关闭配置，先按监控交接调整，因为它会同时影响 exporter。指标 endpoint 使用本机 Alloy 可达的监听地址，集中后端按 Alloy 实际来源开放写入。GitLab 的 Gitaly、Sidekiq、数据库和 Redis 继续承担代码与 CI 所需的核心服务。[外部 Prometheus 接入](https://docs.gitlab.com/administration/monitoring/prometheus/) · [Registry 配置](https://docs.gitlab.com/administration/packages/container_registry/)

Puma 的 2 worker 是本机起步值。用登录、代码浏览、Git HTTP、MR 和 CI 创建任务的并发负载检查延迟、队列和内存，再决定是否增加。对于已有 Registry 数据的实例，先记录镜像、完成需要的 Harbor 迁移和备份后再关闭入口。[Puma 配置依据](https://docs.gitlab.com/administration/operations/puma/)

合并后检查 Ruby 语法、应用配置并验证服务。

```bash
(
  set -euo pipefail
  /opt/gitlab/embedded/bin/ruby -c /etc/gitlab/gitlab.rb
  gitlab-ctl reconfigure
  gitlab-ctl status
  gitlab-rake gitlab:check SANITIZE=true
  free -m
  ps -eo pid,comm,rss --sort=-rss | sed -n '1,20p'
)
```

检查 Prometheus、Alertmanager 和 Registry 已从受管运行服务中停用，Puma 为两个 worker，Web、Git SSH/HTTPS 和新建流水线正常。失败时依据 reconfigure 日志恢复本次配置备份并重跑，保留首错记录。

**内存验收按实际负载比较。** 若实例已有基线，在相同版本和相近负载下记录修改前后稳定期的可用内存、进程 PSS/RSS、Puma worker 数、请求延迟和队列。新装实例记录最终配置的稳态与高峰即可。1.5–2 GB 可以作为优化观察目标，实际释放量取决于原先服务是否启用、worker 数、缓存和负载，不能预先承诺最低收益。RSS 汇总需考虑共享页，结合整机可用内存及服务 cgroup 使用量判断。

阶段交接同时记录 GitLab 配置、GitLab secrets、数据库/仓库备份和恢复版本，向第 12 步交付本机 Alloy 所需 exporter 与日志清单。第 12 步完成前，用服务状态、健康请求和日志进行基础检查。

### GitLab 显式升级流程

仓库保留独立升级脚本 [upgrade-gitlab.sh](../../ansible/scripts/upgrade-gitlab.sh) 与 [gitlab-upgrade.yml](../../ansible/playbooks/gitlab-upgrade.yml)（运行于 `admin` 的 `/home/ops/cnpl-pveprod/ansible`）。升级 GitLab 19.x 须遵守官方必停站规则（`x.2` / `x.5` / `x.8` / `x.11`），并在升级前先完成 PVE VM 快照与后台迁移检查：

```bash
# 1. 查看当前已装版本与软件源内可用版本
./scripts/upgrade-gitlab.sh --list

# 2. 只读预检目标版本、可用磁盘空间及 Batched Background Migrations
./scripts/upgrade-gitlab.sh --check 19.6.1-ce.0.el10
# 或待未来 19.7 发布后按系列解析最新版本预检：
./scripts/upgrade-gitlab.sh --check --latest 19.7

# 3. 执行备份、RPM 升级、gitlab-ctl reconfigure、健康自检并回写默认版本声明
./scripts/upgrade-gitlab.sh --update-default --latest 19.7
```

## 服务验收与交接

与 [05–06 合并实施验收](provisioning.md#验收与交接) 同步核对并交接给[步骤 07](../kubernetes/README.md)：

- 新增服务由各自 role 维护，重跑公共 `base` 不回写引导配置或清除已有服务规则。
- `admin` 和全部节点通过各自系统解析器解析内部服务，时间同步有真实上游与同步状态。
- 私服以匹配域名和受信任 TLS 提供服务，执行 DNF 安装、Harbor 镜像读取、GitLab 代码读写及 Nexus 依赖获取，权限拒绝用例有记录。
- 用干净客户端在外网下载不可用时完成约定物料的安装或获取，记录已缓存物料范围。
- 基础服务重启恢复通过，备份在独立目标可读取并完成恢复校验。待接入的冗余 DNS、备份或出口能力逐项登记。

向第 07 步交接主机清单、DNS/NTP/CA、仓库端点、非秘密版本锁、凭据引用和恢复记录。
