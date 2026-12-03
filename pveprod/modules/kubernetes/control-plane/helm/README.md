# 07-04 Helm 物料与原生 release

在登记的 Rocky admin VM 上以 `ops` 执行。进入 `pveprod/ansible` 后使用现有 Ansible venv，保留其严格主机密钥检查。Mac 可使用临时 Helm 目录做模板检查。

```bash
PATH="$HOME/.venvs/cnpl-ansible/bin:$PATH"
helm_dir=../modules/kubernetes/control-plane/helm
ansible-playbook playbooks/harbor-helm-charts.yml
"$helm_dir/install-helm.sh"
python "$helm_dir/materials.py" publish
```

`harbor-helm-charts.yml` 创建私有 `charts` 项目及限定项目作用域的发布和读取身份，更新受控机器人凭据文件。发布阶段使用 `~/.cnpl-secrets/harbor-robots.json`，分别以 `bootstrap-publisher`、`charts-publisher` 和 `charts-reader` 持有最小权限。临时认证文件位于私有目录，命令退出后清理。节点从仅允许实验内网访问的 `bootstrap` 项目匿名读取镜像。工具通过 CA 信任链连接 Harbor，全部 Chart 通过读身份 OCI pull 和归档摘要复核。镜像复制保留已登记 manifest 的 digest，现有同名标签的摘要不一致时中止。十台节点为 Linux/amd64，新镜像锁定从上游多平台索引核验出的 amd64 manifest，并保留索引摘要作为溯源。07-02 的 Pause 继续使用 Harbor 已有的核验摘要。

Helm 安装器校验发行包 SHA-256 和 Helm 发行签名，安装到 `~/.local/bin/helm`。更新该 CLI 时先审查新版本、平台摘要和签名指纹，更新安装器的受审值，再显式使用 `install-helm.sh --upgrade`。当前 Helm 兼容 Kubernetes 1.35，kubectl 沿用 admin 已安装的 1.35.10。[Helm 发行和摘要](https://github.com/helm/helm/releases/tag/v4.3.2) · [Helm 兼容范围](https://helm.sh/docs/topics/version_skew/)

| 组件 | 归属与版本 | 配置及生命周期 |
| --- | --- | --- |
| Kubernetes 与 kube-vip | kubeadm 1.35.10、kube-vip 1.3.2 | 物料清单供 Ansible bootstrap，kube-proxy 跳过。 |
| Cilium 与 Hubble | admin Helm `kube-system/cilium` 1.20.5 | Linux `ens18`，MTU 1500 客体上 VXLAN 1450，Kubernetes PodCIDR、socket-LB、kube-proxy replacement 及 Hubble Relay/UI。Cilium operator 负责 Cilium CRD 收敛，07-04 的 UI Ingress 和 Gateway API 关闭。 [Cilium 兼容范围](https://docs.cilium.io/en/stable/network/kubernetes/requirements/) |
| Headlamp | admin Helm `headlamp/headlamp` 0.46.0 | 单实例 infra，/dashboard，用户短期 ServiceAccount Token。Pod ServiceAccount 有 in-cluster 发现所需挂载，Chart 不给该账户绑定 ClusterRole。独立登录账号由 Ansible/脚本维护只读 RBAC，无 Secret、exec 和写入权限。[Headlamp Chart](https://github.com/kubernetes-sigs/headlamp/releases/tag/headlamp-helm-0.46.0) |
| Rancher | admin Helm `cattle-system/rancher` 2.15.3 | 单实例 infra，外部 TLS，私有 CA 与 strict agent。Rancher 管理 webhook 和 Fleet 等派生 Helm release 及 CRD。SUSE 矩阵将 Kubernetes 1.35 列入通用集群导入范围，Rancher Server 认证宿主列表包含 RKE2、K3s 和托管服务。本项目的 kubeadm 宿主用于学习。[Rancher 支持矩阵](https://www.suse.com/suse-rancher/support-matrix/all-supported-versions/rancher-v2-15-3/) |

OCI 及镜像登记见 [release-set.json](release-set.json)。Rancher 使用内置 system charts，Helm 模板使用带摘要的镜像，派生控制器从 Harbor 中受核验标签取镜像。派生镜像依据 Rancher 2.15.3 的 Linux 镜像摘要清单选取本地 Rancher、agent、webhook、Fleet 及 hook 所需物料。下游集群供应与可选目录应用需要对应物料。[Rancher 2.15.3 发行与镜像摘要](https://github.com/rancher/rancher/releases/tag/v2.15.3) · [Rancher 内置 system charts](https://ranchermanager.docs.rancher.com/v2.14/getting-started/installation-and-upgrade/resources/local-system-charts)

Rancher Chart 通过 `rancher-config` 把 infra 节点选择和资源预算传给 Fleet controller 与 rancher-webhook。Rancher 为 `fleet-local/local` 专门写入 Kubernetes Service API 的地址和 CA，Fleet agent 注册时优先取本地凭据，再使用全局 API 配置。实际部署后核对 agent 的成功注册、节点位置和 API 地址。由 PVE 转发的 Rancher HTTPS/WebSocket 走登记的 infra 来源。[Rancher 本地 Fleet 集群生成](https://github.com/rancher/rancher/blob/v2.15.3/pkg/controllers/provisioningv2/fleetcluster/fleetcluster.go) · [Fleet agent 注册](https://github.com/rancher/fleet/blob/v0.16.3/internal/cmd/controller/agentmanagement/controllers/cluster/import.go)

镜像按需使用 `--image-jobs 4` 并行复制。出网较慢时可先用 `publish --release cilium` 供应主集群所需物料，再用 `publish --release headlamp --release rancher` 补齐面板。每批均核验基础镜像，同一清单的结果合并到同一个物料文件。

发布后写入 `~/.local/state/cnpl/pveprod-07-04/materials.json`，给 [kubeadm 自举 playbook](../../../../ansible/playbooks/k8s-cluster-bootstrap.yml) 的 `-e @路径` 使用。该文件也保存原始 Chart 包摘要、Harbor OCI manifest Digest、版本及命名空间。Chart-owned Services 使用 ClusterIP，临时管理 NodePort 由 07-04 暴露步骤单独创建。按父级运行手册安排 Cilium 网络验收、面板安装、PVE 入口和浏览器验证顺序。

```bash
python "$helm_dir/releases.py" install cilium
python "$helm_dir/releases.py" install headlamp
python "$helm_dir/releases.py" install rancher
```

安装 Rancher 前，在 admin Vault 或受控取密流程将初始口令写入 `~/.cnpl-secrets/rancher-bootstrap.password`，权限 `0600`。如用其他受控路径，传 `--rancher-password-file`。临时文件经 Helm `--set-file` 注入，初始口令会存在 Helm release Secret 和 Rancher bootstrap Secret 中，首次登录后立即轮换。Rancher 的 `tls-ca` 与 `tls-ca-additional` 使用登记的内部 CA PEM，后者供访问私有 GitLab 等内部服务。证书仍经 PVE HTTPS 路径验收。`server-url` 仅在首次为空时写入，发现不同的既有 URL 会中止。

## 受审升级

将候选版本、Chart 归档与镜像摘要写入受审的 release-set，并提供候选完整 values。为候选版本准备新的带版本标签，保留现用制品。版本与摘要以当前 Kubernetes 和上游发布物为依据，先执行本地 `materials.py render`，再由 admin `materials.py publish`。命令的 `--release-set` 和 `--values-dir` 可用于选择候选文件。升级 Cilium 前复核 CRD 和已启用功能，Rancher 另需传入 `--backup-ref`，其指向第 13 步完成备份后写入的非空、受控记录文件。

```bash
python "$helm_dir/releases.py" plan headlamp --previous-revision 1
# 审阅受控输出中的 manifest、values diff、候选默认 values、API 准入结果
python "$helm_dir/releases.py" upgrade headlamp --previous-revision 1 --reviewed-plan "$reviewed_plan_path"
```

两个动作使用相同的候选 release-set 和 values。升级前后按实际历史 revision 和集群 UID 核对。升级失败时，受控目录保留历史 values、manifest、Helm 状态、事件及 hook Job 日志。Headlamp 可经原 Helm 入口回到确认过的 revision。对 Cilium CRD 与 Rancher 派生资源和持久状态按组件恢复流程判断。完成恢复后先选择并发布原受审物料，用 `record-recovery <release> --previous-revision <恢复后的当前 revision>` 验证该配置并建立运行记录。

## 本地验证

```bash
"$helm_dir/install-helm.sh" --bin-dir "$test_bin_dir"
python "$helm_dir/materials.py" render --helm "$test_bin_dir/helm" --state "$test_state_dir"
```

`render` 下载上游 Chart 后检查归档、版本、appVersion、依赖、安装和升级模板。模板必须使用登记的内部镜像摘要，基础 Chart Services 不分配 NodePort。其余验收需在目标集群完成。
