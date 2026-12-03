# 07-06 MetalLB L2 业务 VIP

MetalLB 负责分配和宣告 `172.22.92.201–210`。Cilium 仍负责 Service 转发，Cilium 的 LB IPAM 地址池和 L2 宣告策略都保持为空。Kubernetes API 继续使用 kube-vip 的 `172.22.92.100`。本阶段从同网段的 admin 验收，业务 VIP 的 VPN 授权和 Gateway 入口在第 08–09 步配置。

| 项目 | 配置 |
| --- | --- |
| 目标集群 | `ProdPVE92`，十台 `v1.35.10` 节点，admin `172.22.92.15` |
| Helm release | `metallb-system/metallb`，MetalLB `v0.16.2`，使用纯 L2 模式 |
| L2 宣告 | `infra01` (`172.22.92.104`) 与 `infra02` (`172.22.92.105`) 的 `ens18` |
| 防火墙 | `7946/TCP` 和 `7946/UDP` 只允许两台 infra 节点彼此访问，写入 runtime 和 permanent 配置 |
| 制品 | Chart 校验归档 SHA-256 后存入 Harbor `charts`。controller 和 speaker 按摘要从 Harbor `proxy-quay-0706` 拉取，由 Harbor 向南京大学的 Quay 镜像回源。探针沿用现有 Bootstrap BusyBox |

Chart SHA-256 和镜像摘要见 [release-set.json](release-set.json)。调度与资源值见 [metallb-values.yaml](metallb-values.yaml)，地址池和宣告见 [layer2.yaml](layer2.yaml)。上游 Chart 的 `crds` 子 Chart 随 release 管理，地址池和宣告对象由入口脚本使用服务端 Apply 管理。[MetalLB v0.16.2](https://github.com/metallb/metallb/releases/tag/v0.16.2) · [MetalLB Helm 安装](https://metallb.io/installation/) · [L2 故障转移](https://metallb.io/concepts/layer2/)

## 执行

在 admin (`ops`) 的仓库根目录运行，复用 07-04 已登记的 kubeconfig、Helm、SSH 及 Harbor Chart 账号。`plan` 可单独运行，使用 API dry-run 校验 namespace 和 CRD，用 ARP 检查尚未分配的 VIP 池，并在 07-06 专用代理已存在时核对其镜像摘要。

```bash
pveprod/modules/kubernetes/metallb/run-07-06 plan
pveprod/modules/kubernetes/metallb/run-07-06 publish
pveprod/modules/kubernetes/metallb/run-07-06 install
pveprod/modules/kubernetes/metallb/run-07-06 verify
pveprod/modules/kubernetes/metallb/run-07-06 accept
```

`publish` 使用 admin 已登记的 Harbor 凭据，创建或核对 07-06 专用代理项目，再从 Harbor 读取并校验全部镜像层。镜像读取成功后发布或复验 OCI Chart。`install` 从 Harbor 拉取并校验 Chart 和镜像清单，配置两节点的 memberlist 防火墙规则，等待 CRD、controller 和 speaker，然后经 webhook 准入提交地址池与宣告。`verify` 核对两个 speaker 的实际位置、地址池配置、防火墙规则和双向 TCP 7946 连通性。

Mac 离线渲染可用本机 Python 环境和已校验的 Helm。若本地尚无 Chart 缓存，`render` 会下载并核验锁定的 Chart。

```bash
pveprod/modules/kubernetes/metallb/run-07-06 render --helm "$(command -v helm)"
```

## 验收

自动验收使用专属 namespace 和临时 `LoadBalancer` Service，从 admin 测试 HTTP。每台 infra 上各有一个探针 Pod，回包包含实际后端节点名。临时转发规则只允许 admin 访问两个探针 Pod 的 `8080/TCP`，自动过期，并在回收时清理。执行漂移前，脚本确认探针 Service 是集群内唯一的 LoadBalancer。

1. 确认 VIP 在登记池内，MetalLB 分配注解、`ServiceL2Status`、ARP MAC 和 HTTP 后端指向同一台 infra。
2. 暂停该节点的 speaker。从 admin 连续访问同一个 VIP，确认 HTTP 恢复、宣告和 ARP 切换至另一台 infra，并记录首个成功响应的时间。admin 上的定时器为 speaker 标签提供独立恢复路径，测试退出时复验两个 speaker 就绪。
3. 删除 Service。确认池分配计数归零、ARP 撤销。同一 VIP 重新分配并通过 HTTP 后再删除，最后确认地址回收和探针资源清理。结果和失败证据保存在 admin 的 `~/.local/state/cnpl/pveprod-07-06/<run>/`。

自动入口覆盖 speaker 退出。整台宣告 VM 停机后的切换仍需在维护窗口验收，届时应记录 PVE VM 状态、VIP 所在节点和 HTTP 恢复时间，并复验 VM 与 speaker 恢复。

## 部署前检查记录

- ProdPVE92 的十台节点均为 Ready，两种 Ceph CSI driver 已注册，Cilium 地址池与 L2 策略为空，当前没有 LoadBalancer Service。
- 在 admin 的 `ens18` 对 `.201` 至 `.210` 发起 ARP 重复地址检查，十个地址均未收到占用响应。
- MetalLB Chart 归档摘要、Helm lint 及安装和升级渲染通过。namespace、九个 CRD、探针 Pod 和 Service 通过真实集群 API dry-run。检查结束后集群仍无 `metallb-system` namespace 和 MetalLB CRD。
- 从 Harbor `proxy-quay` 读取的两份 MetalLB 镜像清单均与锁定摘要一致。直连 Quay 的大层回源较慢，部署使用独立的 `proxy-quay-0706` 代理项目并复验全部镜像层。正式安装和 VIP 数据面结果见[执行记录](../../../records/07-node-baseline/2026-11-25-07-06-metallb.md)。
