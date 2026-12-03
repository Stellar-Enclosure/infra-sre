# 控制面证书和权限基线

目标为 `pveprod-07-04`，`kube-system` UID `d0273516-a649-4372-8292-01e7b69f9b79`。审计在 `admin` 以 `ops` 执行。导出只包含授权对象名称、主体、权限类别、HTTP 状态和控制面检查结果。

## 现场证据

- [变更前基线](../../../records/13-security-and-recovery/audit/before/summary.json)覆盖 154 个 ClusterRole、80 个 Role、105 个 ClusterRoleBinding、75 个 RoleBinding。[集群绑定全量表](../../../records/13-security-and-recovery/audit/before/cluster-role-bindings.tsv)与[高危命名空间绑定表](../../../records/13-security-and-recovery/audit/before/role-bindings-high-risk.tsv)按有效策略规则标注全资源通配、凭据访问、身份提权、权限边界修改、运行时访问和工作负载写入。聚合 ClusterRole 使用 API 返回的已聚合规则。在 RoleBinding 范围内看到 ClusterRole 高危规则时，仅按该命名空间的实际作用域解读。
- [控制面观测](../../../records/13-security-and-recovery/audit/before/control-plane.txt)中，三台的在用 kubeadm 证书均剩余 363 天，最早到期于 2027-11-25 07:57 AST（11:57 UTC）。集群 CA、etcd CA 和前置代理 CA 均到期于 2036-11-22 07:57 AST。cp01 持有初始化应急 `super-admin.conf`，cp02/cp03 为通过 join 加入的控制平面。Cilium kube-proxy replacement 已启用，证书工具在缺少 kube-proxy 配置时继续检查。 [kubeadm 身份行为](https://kubernetes.io/docs/reference/setup-tools/kubeadm/implementation-details/) · [07-04 验收](../../../records/07-node-baseline/2026-11-25-07-04-kubernetes.md)
- 通过本地 etcd 健康检查客户端证书，三个 etcd 3.6.6 成员均可提交健康探测。cp01 为采样时的 leader，无 learner、成员错误或本机 Raft 应用积压。使用集群 CA 和客户端身份连接 API VIP `172.22.92.100:6443`，`/readyz?verbose` 全项通过。
- [匿名 HTTPS 验证](../../../records/13-security-and-recovery/audit/before/anonymous-api.tsv)16/16 符合预期，敏感读取和服务端 dry-run 写入共 12 项均返回 403。四个 200 来自受限健康、版本、kubeadm 单个 `cluster-info` ConfigMap 和 Rancher 单个 `first-login` UI 设置。另审查所有匿名绑定，只授予固定公共健康/版本路径、命名 ConfigMap 和 12 个命名的 Rancher UI 设置读取。 [默认公共信息角色](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#api-discovery-roles)

## 管理员授权核查

| 主体 | 来源与用途 |
| --- | --- |
| `system:masters`、`kubeadm:cluster-admins` | 原生 Kubernetes 应急和管理身份 |
| `cattle-system/rancher`、`cattle-system/rancher-webhook` | 已登记的 Rancher 本地管理控制器与 Webhook 安装角色 |
| Rancher 本地 `root` | 07-04 已登记的管理账号，`cnpl-0704-root-admin` 生成 `globaladmin-root` 和本地全局权限绑定 |
| Rancher 原始 `admin`（`user-f8zbc`） | `admin-user` 引导标签，额外持有全局管理员权限。现场未见 last-login 标签或该身份的现存 Rancher Token。授权审查确认变更前可创建 ClusterRoleBinding |

全资源通配另外见于 Rancher Fleet 本地代理、两个 Rancher/Fleet 本地 `cluster-owner` 自动化身份，以及 Argo CD Application Controller。两个 owner 的 Rancher principal 分别为 `system://local` 和 `system://provisioning/fleet-local/local`，并与 `local` 的系统所有者声明匹配。Argo CD 运行时权限与应用准入分开审查。实测 `baseline` AppProject 只允许登记的源码/Chart 和 `baseline-test`、`baseline-prod`，`baseline-control` 只允许 GitOps 源和 `argocd`。两个项目的集群资源白名单均为空，默认项目未登记来源和目的地，数据管理边界快照通过。

已撤销引导账号的冗余 `GlobalRoleBinding/globalrolebinding-f6xdb`。Rancher 控制器清理两个派生 ClusterRoleBinding，集群绑定由 105 减至 103，命名空间绑定仍为 75。引导账号本身、创建时间和本地身份均保留，创建 ClusterRoleBinding 已拒绝。登记的 `root`、两组 Kubernetes 原生管理身份和两个 Rancher 服务账号共保留五条直接 `cluster-admin` 绑定。真实 `root` 登录、管理员访问和退出均为 200。两套 baseline、Grafana、Prometheus、Alertmanager 与 API VIP 通过严格 TLS。七个 Argo CD Application 均为 `Synced/Healthy`，两套 baseline 的 Java 和 SPA 各有两个可用副本。Stage 10 快照仍为 `b74eaa843d4ed1f2b068378011fff8e6a3ac3100bf4412de967c4bf1e0c5925c`。 [变更后基线](../../../records/13-security-and-recovery/audit/after/summary.json) · [集群绑定](../../../records/13-security-and-recovery/audit/after/cluster-role-bindings.tsv) · [匿名验证](../../../records/13-security-and-recovery/audit/after/anonymous-api.tsv)

首次操作把 dry-run 只写进带请求体的原始 DELETE 查询参数，API 仍执行了已批准的目标删除。复核前置输出后重建语义等价的来源授权声明，服务端 dry-run 创建通过，并再次确认线上来源仍缺失。恢复清单为 `admin:/home/ops/.local/state/cnpl/pveprod-13-audit/globalrolebinding-f6xdb-restore.json`，权限为 0600，父目录为 0700。交付版预览入口只验证前置状态。 [原始删除的 DeleteOptions](https://kubernetes.io/docs/reference/kubernetes-api/definitions/delete-options-v1-meta/)

## 复验入口

在 `admin` 用新目录调用 `python3 -B collect.py /home/ops/.local/state/cnpl/pveprod-13-audit/<批次>`，同时复验三台证书、etcd 和 API VIP。添加 `--rbac-only` 时，只刷新授权与匿名接口验证。

`retire-rancher-bootstrap-admin.py` 默认校验身份、平台端点、Stage 10 与撤权状态。批准的执行入口为 `python3 -B retire-rancher-bootstrap-admin.py --apply`，只匹配 Rancher 引导 `GlobalRoleBinding/globalrolebinding-f6xdb` 及它的 UID/resourceVersion。脚本执行前后通过原登记受控路径验证 `root` 的真实严格 TLS cookie 登录、集群管理员读回和注销。通过 Rancher 2.15.3 控制器删除派生绑定，保留两个原账户。先在 `admin` 的 0700 审计目录保存源声明，单文件权限 0600。发生回归时恢复原来源声明，等待控制器重建两个派生绑定。 [Rancher 的绑定生命周期](https://github.com/rancher/rancher/blob/v2.15.3/pkg/controllers/management/auth/globalroles/globalrolebinding_handler.go#L167-L192) · [派生管理员授权](https://github.com/rancher/rancher/blob/v2.15.3/pkg/controllers/managementuser/rbac/globalrolebinding_handler.go#L118-L156)
