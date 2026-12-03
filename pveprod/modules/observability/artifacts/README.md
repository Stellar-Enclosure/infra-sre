# 第 12 阶段制品锁

| Chart | 版本 | 运行版本 |
| --- | --- | --- |
| Prometheus | 30.0.1 | Prometheus v3.16.0，Alertmanager v0.35.1，kube-state-metrics v2.20.0 |
| Grafana | 14.6.1 | 13.3.2-distroless |
| Loki | 21.6.0 | 3.7.10 |
| Tempo | 3.2.1 | 3.1.1 |
| Alloy | 1.16.0 | v1.22.0 |
| Metrics Server | 3.14.0 | v0.9.0 |
| Node Problem Detector | 2.3.14 | v0.8.19 |

[Chart 锁](charts.tsv) 固定上游归档 SHA-256 与 Harbor OCI manifest 摘要。[镜像锁](images.tsv) 固定 Harbor 来源及 `linux/amd64` manifest 摘要。Chart 安装使用 `oci://harbor.k8s.internal.egon.top/stage12-observability/charts/<name>@sha256:…`，Pod 使用 `harbor.k8s.internal.egon.top/stage12-observability/<name>:<tag>@sha256:…`。没有单独摘要字段的 Chart 可在 tag 值中附加 `@sha256:…`，部署前以渲染后的镜像字段核对。

Prometheus 30.0.1 的归档同时通过上游索引及 `.prov` 签名验证，签名密钥指纹为 `E2F102EFA9ACD882585BFE1A27252B168248743B`。上游 31.0.0 发布归档与索引摘要有差异，本次使用运行版本相同的 30.0.1。 [Prometheus Helm 上游](https://prometheus-community.github.io/helm-charts/)

Loki 社区 Chart 用 `deploymentMode: Monolithic` 和 `singleBinary.replicas: 1` 表达单体部署，关闭其他部署目标。Tempo 使用 `-target=all`，其单体架构在进程内向 metrics-generator 转发。 [Loki 单体文档](https://grafana.com/docs/loki/latest/setup/install/helm/install-monolithic/) · [Tempo 部署模式](https://grafana.com/docs/tempo/latest/reference-tempo-architecture/deployment-modes/)

## Harbor 权限与复核

`stage12-observability` 是私有本地项目，全部标签启用不可变规则。仅在登记的 `admin` 上运行以下入口。项目初始化复用第 06 步 Harbor 管理工具，按需维护两个项目级机器人。现有账号校验权限后继续使用。凭据在 `~/.cnpl-secrets/stage12-harbor-robots.json`，权限 `0600`。`import` 用于制品同步，`read` 仅允许拉取。

```bash
python3 harbor_project.py
python3 verify-locks.py
```

验证从 Harbor 按摘要拉回每个 Chart 并对比归档，逐个复核镜像 tag、摘要和平台。恢复 Chart 时使用锁内的上游 URL 取得相同归档并检查 SHA-256，Prometheus 另校验同名 `.prov`。恢复镜像可运行 `python3 verify-locks.py --restore-images`，该选项只从锁定 Harbor 来源按摘要补齐缺失的镜像标签，使用 `skopeo copy --preserve-digests`，拒绝与锁定值冲突的现存标签。部署继续引用锁内摘要。

## Alloy 宿主机包

[安装包锁](packages.tsv) 固定 Debian 13 与 Rocky 10 的 Alloy v1.22.0 AMD64 包。两份包从 `admin` 受控分发，目录为 `/home/ops/.local/state/cnpl/pveprod-12-artifacts/packages`。Debian 包 SHA-256 已对照 Grafana 签名 APT 索引。Rocky 包使用签名的 RPM 仓库版本，复核 `repomd.xml` 签名、索引 SHA-256 与 RPM RSA 签名。两个仓库签名指纹均为 `B53AE77BADB630A683046005963FA27710458545`，RPM 公钥位于 `packages/rpm-repo/gpg.key`。分发后逐台按包锁复核。 [Grafana Alloy Linux 安装文档](https://grafana.com/docs/alloy/latest/set-up/install/linux/)

补强新增 Harbor 原生 exporter v2.15.5，镜像锁登记私有项目中已验证的 AMD64 manifest。原始上游为 `docker.io/goharbor/harbor-exporter:v2.15.5`。恢复时先按摘要把制品导入已登记 Harbor，再启动原生出口。 [Harbor 宿主机配置](../host-alloy/README.md)
