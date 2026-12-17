# Stellar Enclosure Infra & SRE

本目录集中存放 **Stellar Enclosure（星垣）** 底层基础设施与 SRE 运维底座资产，与业务应用拓扑及 GitOps 仓库 `platform-deploy/` 物理分离、通过稳定平台契约逻辑对接。

> **安全边界**：本目录仅限本地管理端与内网受控环境使用，**严禁推送至远程公网 GitHub**。所有口令、私钥、代理订阅地址与 TLS 证书材料保存在受控路径，不进入版本控制。

## 目录结构

| 目录 | 定位与现状 |
| --- | --- |
| [pveprod/](pveprod/README.md) | **Proxmox VE 9.2 生产底座（01–13 阶段全量已验收）**：15 台 Rocky Linux 10 VM、K8s `v1.35.10`、Cilium `1.20.5` + Gateway API `1.6.3` + MetalLB、Ceph `20.2.5` + CSI、CNPG PostgreSQL 18 + pgvector / OT Redis Cluster / RabbitMQ、GitLab CE + Runner + BuildKit + Harbor + Nexus + Argo CD + Argo Rollouts、Grafana LGTM + 完整 Prometheus/Alertmanager（Telegram）+ 集群内外 Alloy + 5 层自愈、原生 CEL 准入护栏 + Velero 与每日滚动加密灾备。 |
| `vsphere/` | **vSphere 底座预留目录**（当前为空，后续接入 vSphere 集群时按同等契约补齐）。 |

## 与 `platform-deploy/` 的分权边界

- **`infra-sre/`（本目录，低频变更）**：负责物理机/虚拟化、网络/VPN/DNS/CA、Kubernetes 与 CNI/Gateway、外部中间件与存储（`data-test`/`data-prod`）、CI/CD 平台、全栈可观测（`observability`）与备份灾备。
- **`platform-deploy/`（业务应用拓扑，高频变更）**：仅维护星垣微服务工作负载、GAMMA 东西向路由、应用级 RBAC 及对接本底座的环境 Overlay（例如 `overlays/pve-test/` 按共享底座 `foundation/` 与业务域 `apps/<域>/` 组织 Argo CD Application），通过 Harbor 镜像摘要、Gateway 域名、数据服务 DNS、Alloy 采集/OTLP 端点与 CEL 标签对接。

## 常用运维入口

- [PVE 9.2 部署总览](pveprod/README.md)
- [ProdPVE92 Day-2 生产运维总手册](pveprod/RUNBOOK.md)
- [集群组件升级 SOP](pveprod/UPGRADE.md)
- [生产技术基线](pveprod/SELECTIONS.md)

- [Day-2 运维门面与安全级别](pveprod/ops/README.md)
- [公共 Python 库与路径约定](pveprod/lib/README.md)
- [Makefile：默认帮助与离线验收](pveprod/Makefile)
- [第二步离线交付报告](pveprod/docs/step2-report.md)

- [现态功能模块](pveprod/modules/README.md)
- [冷启动与重建顺序](pveprod/bootstrap/README.md)
- [独立演练](pveprod/drills/README.md) / [历史记录](pveprod/records/README.md)
- [第三步模块迁移报告](pveprod/docs/step3-report.md)
