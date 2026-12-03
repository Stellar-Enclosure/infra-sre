# 2026-11-25 阶段 05–06 制品源补齐

目标为 `ProdPVE92` 的基础服务 VM 911–915 和 Kubernetes VM 1001–1010。使用 admin 控制端按单台 worker 试点、基础服务、十台 Kubernetes 节点的顺序交付。首次新建流程见 [05–06 制品源交接](../../modules/vm-foundation/provisioning.md#制品源交接)。

## 部署结果

- Harbor 配置 Docker Hub、Kubernetes Registry、Quay、GHCR、GCR、MCR、Public ECR 的代理项目。containerd 与 Podman/Skopeo 使用内网 Harbor。PVE 公网 Harbor 反代拒绝代理项目的镜像拉取。
- Nexus 实机管理 36 个仓库。新增 GitLab CE RPM 代理、Gradle 插件代理、Go 与签名校验数据库、RubyGems、Ansible Galaxy、NuGet v3 消费配置和 Node.js/Gradle 分发。Harbor VM 的 Docker CE RPM 与 GitLab CE RPM 均改由 Nexus 提供。
- PVE Mihomo 对常规 VM 和 Pod 拒绝已登记的公网制品域名。Harbor Docker 自举、admin 物料与故障恢复、DNS 与 Nexus 自身 Rocky RPM、PVE 宿主 APT 保留独立入口。原始 DNF 文件及历次内容版本在 `/etc/yum.repos.d/cnpl-disabled`；网关保留配置备份。

## 现场验收

| 范围 | 实测 |
| --- | --- |
| 15 台 VM | [verify-artifact-sources.yml](../../ansible/playbooks/verify-artifact-sources.yml) 全量 15 台通过，均成功读取 Harbor manifest 和镜像层并校验摘要，从 Nexus 下载 npm 包 |
| 13 台常规 RPM 客户端 | 逐台核对 DNF 启用仓库、下载 Nexus repomd 及签名 `basesystem` RPM，校验成功 |
| `dns`、`nexus` | 启用的 DNF 仓库为独立 Rocky BaseOS/AppStream/Extras，参与同一轮 Harbor/npm 验收 |
| 10 台 Kubernetes 节点 | 用 `crictl pull docker.io/library/busybox:1.37` 验证原始镜像名，Harbor access log 有 .101–.110 每台的成功记录；未登记源在 containerd 被拒绝；配置后 10 台仍为 Ready，Pod 镜像地址全部为 Harbor |
| Storage、admin、Harbor VM | 3 台 storage 用 Podman 拉取原始 Kubernetes Registry 镜像名，admin 用 Skopeo 读取原始 Kubernetes Registry 和 Docker Hub 镜像名，Harbor VM 用 Docker 拉取内网代理项目镜像 |
| Harbor 回源 | 7 个上游端点均为 healthy，各读取 1 个样本 manifest。Docker Hub 专用代理组用 token 服务检查节点，Google 仓库后端也使用该组；平台关键镜像仍由 Bootstrap 项目按摘要供应 |
| 公网/网关 | Harbor 公网代理项目路径返回 403，健康入口返回 200。worker02 的 Maven Central 与 NJU 直连在 Mihomo 命中 REJECT，Nexus 内网健康入口返回 200 |
| 建机前置 | `provision-k8s-vms.sh --action preflight --batch all` 在 PVE 校验模板、两个私服的 HTTPS 和现有 VM 状态通过 |

CI 依赖配置见 [使用说明](../../ci/README.md)。实跑 `npm pack` 和 `pip download` 均成功从 Nexus 下载。另通过 Nexus 读取了 Maven JAR、Gradle 插件 POM、Go module 与签名校验数据、NuGet v3 索引、RubyGems 包、Galaxy API 和分发校验文件。Node.js 的新增 raw 仓库指向南京大学镜像，校验清单可通过 Nexus 读取，完整冷下载样本仍超时。本轮 npm 测试使用经 SHA-256 核对的临时 Node.js 工具，npm 包通过已生成的 CI 配置从 Nexus 获取。GitLab 当前有 0 个已注册 Runner，真实 Runner/BuildKit 作业在第 11 步验收。

控制端入口已同步至 `admin:/home/ops/cnpl-pveprod`。PVE 的 Mihomo 与 07 建机脚本已同步至 `/root/cnpl-pve9`。两台私服和全部 15 台 VM 重跑均为 `changed=0`。本轮 Ansible 部署和逐机验收日志保存在 admin 的 `/home/ops/.local/share/cnpl/pveprod-artifacts.i8fw4X`。正式业务组件和 Kubernetes 工作负载未在本轮重部署。
