# 第 13 阶段制品锁

| 制品 | 固定版本 | 内网 Harbor |
| --- | --- | --- |
| Velero Helm Chart | 12.2.5 | `stage13-recovery/charts/velero` |
| Velero 控制器和管理 CLI | v1.18.2 | `stage13-recovery/velero` |
| Velero AWS 插件 | v1.14.4 | `stage13-recovery/velero-plugin-for-aws` |
| 滚动清理 Python 工具 | 3.14.10-slim-trixie | `stage13-recovery/python-cleanup` |

Chart 12.2.5 的 `appVersion` 为 1.18.2。AWS 插件兼容矩阵将 1.14.x 对应到 Velero 1.18.x，Velero 1.18 上游测试覆盖 Kubernetes 1.35.0。清理工具沿用第 12 步已锁定的 Python AMD64 镜像，复制后摘要保持一致。 [Chart 发布](https://github.com/vmware-tanzu/helm-charts/releases/tag/velero-12.2.5) · [Velero 兼容性矩阵](https://github.com/velero-io/velero#velero-compatibility-matrix) · [AWS 插件兼容性矩阵](https://github.com/velero-io/velero-plugin-for-aws#compatibility)

[Chart 锁](charts.tsv) 登记上游归档 SHA-256 和 Harbor OCI 摘要。安装使用 `oci://harbor.k8s.internal.egon.top/stage13-recovery/charts/velero@sha256:…`。[镜像锁](images.tsv) 登记各 `linux/amd64` manifest 的 SHA-256，Pod 使用 `harbor.k8s.internal.egon.top/stage13-recovery/<name>@sha256:…`。CRD 随同一份 Chart 分发，由 `admin` 的现有 `kubectl` 安装或升级。

## 复验与补齐

在登记的 `admin` 上以 `ops` 执行。Harbor 项目为私有，所有标签受不可变规则保护。两个项目机器人分别允许导入和只读拉取，受控文件位于 `/home/ops/.cnpl-secrets/stage13-harbor-robots.json`，权限为 `0600`。

```bash
python3 -B harbor_project.py
python3 -B sync.py --install-cli
```

`sync.py` 按摘要拉回 Chart 并比对上游归档 SHA-256，逐个复核镜像标签、摘要和平台。`--install-cli` 从同一份控制器镜像提取 `velero`，先核对 manifest、层与二进制的 SHA-256，再安装到 `/home/ops/.local/bin/velero`。已有二进制需要匹配[管理工具锁](admin-tools.tsv)。宿主加密与 S3 客户端复用 `admin` 已安装的 OpenSSL 3.5.9 和 python3-boto3 1.35.81，两份 RPM 安装头分别记录 Rocky 和 EPEL RSA 签名，Nexus 客户端启用 `gpgcheck=1`。

`python3 -B sync.py --restore --install-cli` 只补齐缺失的不可变标签，拒绝同标签下与锁不同的摘要。Chart 优先读取 `/home/ops/.local/state/cnpl/pveprod-13-artifacts/downloads/velero-12.2.5.tgz`，也可从锁定的官方 HTTPS URL 重新取得。归档 SHA-256 与官方 Helm 索引及 GitHub release 资产一致。补齐时保留 [原 OCI 元数据](chart-oci) 以复现锁定的 manifest 摘要。 [官方 Helm 索引](https://vmware-tanzu.github.io/helm-charts/index.yaml)

两个 Velero 镜像优先从已登记的 Harbor proxy 按摘要取得。若冷缓存回源失败，在管理端从官方映像库按锁定的 AMD64 manifest 摘要获取 OCI layout，并将 layout 传至 `admin:/home/ops/.local/state/cnpl/pveprod-13-artifacts/downloads/<name>`。导入前复核源 manifest 摘要，使用 `skopeo copy --preserve-digests` 保持原摘要。导入后的部署只引用内网 Harbor 地址。

```bash
crane pull --format=oci --platform=linux/amd64 'docker.io/velero/velero@sha256:a77d493b80f622e0bed1b9a19fea40a48d427de24e82be3f64824528b1ab7ecb' velero
crane pull --format=oci --platform=linux/amd64 'docker.io/velero/velero-plugin-for-aws@sha256:7f4298192ac4482d233fe62dd56d0a807606687724e8c1a549886508e5e2c346' velero-plugin-for-aws
```
