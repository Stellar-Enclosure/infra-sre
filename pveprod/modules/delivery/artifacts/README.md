# 第 11 阶段 Harbor 与 Nexus 物料

- [镜像锁](images.tsv) 记录源代理路径和 `linux/amd64` manifest 摘要。部署引用 `harbor.k8s.internal.egon.top/stage11-platform/<name>@sha256:…`。Runner manager 可补充固定 tag 供 Chart 正确拼接。
- [Chart 锁](charts.tsv) 同时记录上游归档 SHA-256 与 Harbor OCI manifest 摘要。安装 Chart 从 `oci://harbor.k8s.internal.egon.top/stage11-platform/charts/<name>@sha256:…` 拉取。
- Argo Rollouts Chart `2.43.12` 对应控制器 `v1.10.2`。Gateway API 插件 `v0.18.0` 直接使用锁定的官方 Alpine 镜像，initContainer 将 `/bin/rollouts-plugin-trafficrouter-gatewayapi` 复制到控制器的插件卷。控制器以本地文件加载插件。镜像内二进制的实测摘要为 `sha256:7b7c0a92378bcd6871142670ac6fe2a523ecdcc522a3f8be9a907665fc5ed5e8`。 [Argo Rollouts 发布](https://github.com/argoproj/argo-rollouts/releases/tag/v1.10.2) · [Gateway API 插件发布](https://github.com/argoproj-labs/rollouts-plugin-trafficrouter-gatewayapi/releases/tag/v0.18.0)
- Baseline 两个项目分别使用 `baseline-java` 和 `baseline-spa`。发布 Chart 路径为 `<project>/charts/<chart-name>`，三个正式项目的 `charts/**` 版本标签设为不可变。两个 Baseline 项目推送时调用既有 Trivy 扫描。

在第 06 步的 `admin` 上由 `ops` 运行。沿用 `~/cnpl-pveprod` 现有 Harbor 配置模块及受控管理员凭据。

```bash
python3 harbor-projects.py
bash mirror-images
bash verify-charts
bash install-rollouts-cli
```

账号记录由脚本保存至 `/home/ops/.cnpl-secrets/stage11-harbor-robots.json`，权限为 `0600`。每个应用发布身份只允许读平台基镜和读写对应应用项目。Runner、Argo CD、运行集群分别使用读身份。

[`admin` CLI 锁](admin-tools.tsv) 记录与控制器同版本的 `kubectl-argo-rollouts`。复装脚本从 Harbor 按镜像摘要取得官方 OCI 包，校验镜像、文件层和二进制摘要，再将 CLI 提取至 `/home/ops/.local/bin/kubectl-argo-rollouts`，运行 `kubectl argo rollouts version` 核对版本。已有匹配上游发行文件 SHA-256 的安装也可继续使用。

第 06 步的 Nexus `maven-public` 与 `npm-public` 组继续使用，`cnpl-reader` 仅有各仓库 browse/read 权限。Maven 和 npm 的构建端配置复用 [CI 制品源](../../../ci/README.md)，镜像构建保留该目录的 BuildKit 源策略。
