# 第 11 阶段 GitLab Runner

Runner 19.5.4 与 GitLab CE 19.5.8 使用同一 minor 版本。安装从 Harbor 读取 0.94.4 OCI Chart 摘要及 manager、helper、CI job 基础镜像摘要。管理 Pod 位于 `ci-runner`，两个发布 worker 使用已有 worker 角色标签。保护 Runner `stage11-release` 只关联私有烟测和两套 Baseline 源码项目。重型任务并发从 1 起步。

`ci-runner` 和仅用于凭据负向验收的 `ci-check` 执行 PSA restricted。`ci-build` 执行 PSA baseline，保留 restricted 审计与告警。Job 以 UID/GID 1000 运行，无 Kubernetes API token，无宿主目录或宿主命名空间。下载由已锁定的 Kubernetes 镜像和 Cilium 分区控制。发布任务出网限 CoreDNS 及 GitLab、Harbor、Nexus 的内网 HTTPS。Manager 额外可访问 Kubernetes API。

BuildKit 由每个发布 Job 临时启动，使用 native snapshotter 与 Job 私有进程命名空间，不保留跨 Job 构建缓存。两个 worker 安装从 containerd RuntimeDefault 派生的 Localhost seccomp 规则。仅受保护 Runner 的 build 容器可使用该规则及 SETUID/SETGID 完成 RootlessKit 子 UID/GID 映射。其 helper 和 init 容器保持 RuntimeDefault、无附加 capability 和无提权。节点的 SELinux Enforcing 和 firewalld 保持启用。当前发布模式先用语言工具生成产物，再通过 `COPY` 封装运行镜像。烟测中的 Dockerfile `RUN` 在 runc 挂载 devpts 时被现有容器安全策略拒绝。发布提交与 Dockerfile 都必须按项目的保护分支管理。[GitLab Rootless BuildKit](https://docs.gitlab.com/ci/docker/using_buildkit/) · [BuildKit rootless 限制](https://github.com/moby/buildkit/blob/v0.35.0/docs/rootless.md)

在 admin 上使用锁定 kubeconfig。先按 `namespace.yaml` 准备命名空间，配置 `access.yaml`、`network.yaml` 和 `quota.yaml`。执行 `install-rootless-seccomp.sh` 时脚本核对集群 UID、worker 身份与节点安全状态。该步骤不会重启 kubelet 或 containerd。按受控流程创建 GitLab project runner。以新 GitLab Runner authentication token 放在 Secret 的 `runner-token` 键，`runner-registration-token` 键留空。烟测项目初次引导可在 GitLab VM 使用 `bootstrap-smoke-token.rb` 生成临时 PAT，再在 admin 使用 `bootstrap-smoke.py` 注册并注入受保护变量。其输出路径只供 admin 访问。验收后用 `--revoke-bootstrap-pat` 撤销 PAT。

`create-secrets.py` 使用 admin 已配置的 CA 和平台项目只读 robot 生成命名空间注册、CA、镜像拉取引用。使用制品台账提供 `STAGE11_RUNNER_CHART`、`STAGE11_RUNNER_MANAGER`、`STAGE11_RUNNER_HELPER`、`STAGE11_CI_TOOLS` 摘要引用，调用 `install-manager.sh`，将当前 Maven、Node 和 BuildKit 摘要逐项加到发布 Runner Job allowlist。

```bash
export KUBECONFIG=/home/ops/.kube/pveprod-07-04.conf
bash install-manager.sh stage11-release \
  --seccomp cnpl/stage11-rootless.json \
  --allowed-image "$STAGE11_MAVEN" \
  --allowed-image "$STAGE11_NODE" \
  --allowed-image "$STAGE11_BUILDKIT"
```

升级前在 GitLab 暂停 Runner，等在途 Job 结束，再更新精确物料或 Helm values。升级失败时保留事件和流水线记录，使用 Helm 历史回到上一可用 revision 后从 GitLab 恢复接单。清理 Localhost profile 前，先确认所有使用该 profile 的 Job 已结束并移除 Runner 声明引用。

烟测源在 `smoke/`。将模板中的制品引用换成台账中已同步并校验过的摘要，与 `pveprod/ci` 约定的制品源及配置生成器一起装入 GitLab 私有烟测项目。重复验收时给 `smoke-submit.py` 加 `--fresh-run`，使用新提交和不可变镜像标签。验证保护分支的冷 Maven/npm、Harbor 镜像内容和源策略拒绝，以及非保护分支的凭据缺失。烟测负向 Runner 只关联烟测项目，锁定项目关联并在验收结束后暂停。销毁临时 PAT 前收集流水线证据，销毁后确认旧凭据请求返回 HTTP 401。

Wave 3 先在 Demo 项目执行 `git push origin feature/unprotected-test`。确认流水线已生成等待执行的 `protected-variable-check`，随后在 admin 传入刚推送的完整提交。

```bash
python3 verify-demo-unprotected.py --temporary-admin-pat \
  --java-sha "$STAGE11_JAVA_FEATURE_SHA" --spa-sha "$STAGE11_SPA_FEATURE_SHA"
```

可单独传入其中一个 Demo。工具要求候选流水线只含约定的负向任务，且相关项目无其他可运行任务。它临时关联并恢复隔离 Runner ID 2，回读指定任务结果和验收标记，再暂停 Runner 并回读仅关联原烟测项目。工具在 GitLab VM 为已有管理员身份签发本次验收专用的 `api` PAT，GitLab 设定次日过期。PAT 只保留在 admin 受控目录的 0600 文件中，验收结束即按 ID、名称和用户核验后撤销，HTTP 401 回读通过后删除本地副本。使用已有运维凭据时传入 `--pat-file`。需要恢复 Runner 关联与暂停状态时，将 `--restore` 与现有运维 PAT 一起使用。
