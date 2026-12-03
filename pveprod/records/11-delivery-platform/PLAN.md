# 第 11 阶段执行计划（Argo CD + Argo Rollouts + GitLab CI + Demo 灰度发布）

[阶段规范](../../modules/delivery/README.md) · [上一步记录](../10-storage-and-data/2026-11-26-10-stateful-data.md) · [CI 制品源](../../ci/README.md)

本计划严格聚焦于 **4 项核心交付**：
1. 安装 **Argo CD**（独立内网子域名 `https://argocd.k8s.internal.egon.top/`）与 **Argo Rollouts**（集成 Gateway API Traffic Router 插件）；
2. 安装 **GitLab CI（GitLab Runner + Rootless BuildKit）**，打通 `dev` / `master` 双分支自动触发与 GitLab Webhook 通知 Argo CD；
3. 部署 **Demo 前后端分离项目**（Spring Boot 4 + JDK 25 / Vite + TypeScript + React，接入现有 PG/Redis/RabbitMQ 且 `test`/`prod` 严格分离）；
4. 跑通 **`git push dev` → 自动部署 `test`** 与 **`git push master` → 自动触发 `prod` Argo Rollouts 金丝雀灰度发布（10% → 50% → 100% 及 `abort` 自动回滚）**。

所有操作在 `admin`（`172.22.92.15`，`ops` 用户，kubeconfig `/home/ops/.kube/pveprod-07-04.conf`）执行。

---

## 1. 范围边界与明确不做（Out of Scope）

### 1.1 明确不做（严禁触碰）
- **严禁 Argo CD 接管第 10 步数据服务（PG / Redis / RabbitMQ）**：
  - **禁止运行 `takeover/` 下的任何脚本**；
  - 禁止为 `root/platform-data`、`cnpg-system`、`redis-operator`、`rabbitmq-system`、`data-test`、`data-prod`、`platform-access` 创建任何 Argo CD Application 或 AppProject；
  - 第 10 步已稳定运行的数据服务和面板保持原状，本阶段**仅作为业务客户端消费**。
- **暂不接入现有真实业务仓库**：本阶段仅用 Demo 前后端分离项目验证交付链与灰度发布。

### 1.2 环境与安全红线
- Mac 仅作管理端，严禁启动 Docker/kind/k3d/Podman；严禁关闭 SELinux（保持 `Enforcing`）、firewalld、TLS 校验、PSA 或 BuildKit 源策略。
- 所有口令与 Token 仅经受控路径（`admin:/home/ops/.cnpl-secrets/` `0600`、Kubernetes Secret、GitLab masked & protected 变量）注入，严禁进入 Git、镜像、CI 日志或归档文档。
- `storage01–03` 保持污点，严禁调度任何 Argo CD、Argo Rollouts、Runner、CI Job 或 Demo Pod。

---

## 2. 架构拓扑与锁定物料

### 2.1 域名与流量路径（全部复用 Gateway VIP `172.22.92.201`）
| 服务 | 独立内网子域名（根路径 `/`） | 后端路由 | 访问与隔离边界 |
| --- | --- | --- | --- |
| Argo CD | `https://argocd.k8s.internal.egon.top/` | `/` → Argo CD UI（含 Rollout 视图）+ `--grpc-web` CLI | 内部 CA；仅管理 VPN (`10.77.21.0/24`) 与 `admin` (`172.22.92.15`) |
| Demo Test | `https://baseline-test.k8s.internal.egon.top/` | `/api` → `baseline-java`；`/` → `baseline-spa` | `workload.egon.top/environment=test`，仅连 `data-test`，禁止访问 `data-prod` |
| Demo Prod | `https://baseline-prod.k8s.internal.egon.top/` | `/api` → `baseline-java-{stable,canary}`（由 Argo Rollouts 动态调权）；`/` → `baseline-spa-{stable,canary}`（由 Argo Rollouts 动态调权） | `workload.egon.top/environment=prod`，仅连 `data-prod`，禁止访问 `data-test` |

### 2.2 Demo 数据依赖映射（复用第 10 步，test 与 prod 严格分离）
| 环境 | 命名空间 | PostgreSQL（TLS `verify-full`） | Redis Cluster（TLS + ACL） | RabbitMQ（AMQPS `5671`） |
| --- | --- | --- | --- | --- |
| Test | `baseline-test` | `pg-test-{rw,ro}.data-test.svc.cluster.local:5432`（`app_migrate` / `app_runtime`） | `redis-test-leader.data-test.svc.cluster.local:6379`（`redis-app`） | `rabbitmq-test.data-test.svc.cluster.local:5671`（vhost `app-test`） |
| Prod | `baseline-prod` | `pg-app-{rw,ro}.data-prod.svc.cluster.local:5432`（`app_migrate` / `app_runtime`） | `redis-prod-leader.data-prod.svc.cluster.local:6379`（`redis-app`） | `rabbitmq-prod.data-prod.svc.cluster.local:5671`（vhost `app-prod`） |

### 2.3 锁定物料（全部入 Harbor 并锁 `@sha256`）
- **既有锁清单**（[artifacts/charts.tsv](../../modules/delivery/artifacts/charts.tsv)、[artifacts/images.tsv](../../modules/delivery/artifacts/images.tsv)）：
  - Chart：`argo-cd 10.19.1`、`gitlab-runner 0.94.4`；
  - 镜像：`argocd:v3.6.3`、`argocd-redis:8.6.4-alpine`、`gitlab-runner:alpine-v19.5.4`、`gitlab-runner-helper:x86_64-v19.5.4`、`buildkit:v0.35.0-rootless`、`helm-kubectl:4.2.2`、`maven:3.9.15-eclipse-temurin-25-noble`、`eclipse-temurin:25-jre-noble`、`node:24.17.0-bookworm`、`nginx-unprivileged:1.30.8-alpine`。
- **本计划新增锁定物料（同步至 Harbor `stage11-platform` 并补登记到 `artifacts/`）**：
  - **Argo Rollouts** Helm Chart（`argo/argo-rollouts` 最新稳定版）及控制器镜像；
  - **Gateway API Traffic Router 插件**（`argoproj-labs/rollouts-plugin-trafficrouter-gatewayapi` Linux amd64 二进制，经受控 initContainer 镜像或内置镜像注入控制器，**严禁控制器运行时直连 GitHub 公网下载插件**）；
  - `admin` 安装 `kubectl-argo-rollouts` 插件（用于命令行 `get rollout` / `promote` / `abort` 验收）。
- **Nexus**：复用第 06 步 `maven-public` 与 `npm-public` 代理组（只读账号 `cnpl-reader`）。

---

## 3. 分波次执行计划

### Wave 1：交付平台安装（3 路并行，主 Agent 汇合）

#### 1A. Harbor 项目、镜像与 Chart 同步（`artifacts/`）
1. 补齐 Argo Rollouts Chart、控制器镜像及 Gateway API 插件制品的同步与 `@sha256` 锁定。
2. 在 `admin` 执行 `harbor-projects.py`、`mirror-images`、`verify-charts`，建立 `stage11-platform`、`baseline-java`、`baseline-spa` 项目、不可变 Chart 规则、Trivy 扫描与最小权限 robot；核验 Nexus `maven-public` / `npm-public` 只读连通。

#### 1B. GitLab Runner + Rootless BuildKit（`runner/`）
1. 部署 `ci-runner`（PSA `restricted`）、`ci-build`（PSA `baseline`）、`ci-check`（PSA `restricted`）的命名空间、RBAC、配额与 NetworkPolicy（出网仅限 CoreDNS 与 GitLab/Harbor/Nexus 内网 HTTPS）。
2. 在 `worker01–02` 安装 Localhost seccomp：`bash runner/install-rootless-seccomp.sh`（不重启 kubelet/containerd）。
3. 执行 `create-secrets.py` + `install-manager.sh stage11-release`（并发 = 1，镜像白名单锁定 Maven/Node/BuildKit 摘要）。
4. **门禁**：完成正负向烟测（Nexus 冷缓存拉依赖、Rootless BuildKit 推 Harbor 拿 `@sha256`、`buildkit-source-policy.json` 拦公网基础镜像、非保护分支在 `ci-check` 拿不到发布凭据），撤销临时 PAT 并暂停负向 Runner。

#### 1C. Argo CD + Argo Rollouts 安装（`argocd/` + `argo-rollouts`）
1. **Argo CD**（`argocd` 命名空间，调度到 `infra01–02`）：
   - 用 Harbor 锁定 Chart/镜像安装 Argo CD，仅对接 `root/baseline-gitops` 与 Demo OCI Chart（`oci-baseline-java`、`oci-baseline-spa`），**不注册 `root/platform-data`**；
   - 发布 `argocd.k8s.internal.egon.top` 内网 DNS（指向 `172.22.92.201`），验收 `./stage verify`、Web UI HTTPS 200、`argocd login --grpc-web` 与非授权来源拒绝。
2. **Argo Rollouts**（`argo-rollouts` 命名空间，调度到 `infra01–02`）：
   - 用 Harbor 锁定 Chart/镜像安装 Argo Rollouts，挂载预打包的 **Gateway API Traffic Router 插件**（`config.trafficRouterPlugins` 指向本地路径，零公网下载），配置最小 RBAC 允许其读写 `baseline-prod` 的 `HTTPRoute`；
   - 验证控制器 Ready、插件加载成功、`kubectl argo rollouts version` 可用。

---

### Wave 2：Demo 项目、双分支自动 CI 与 Argo Rollouts 声明（2 路并行 + 主 Agent 汇总）

#### 2A. 改造双分支 CI 流水线（`ci/release.yml` & `ci/publish-release.sh`）
- 在 `root/baseline-java` 与 `root/baseline-spa` 建立 **`dev`** 与 **`master`** 两条保护分支（`feature/*` 为非保护分支）：
  - **`git push origin dev`（保护分支）**：自动触发 CI → Nexus 拉依赖/测试 → BuildKit 推 Harbor（`@sha256`）→ `helm push` OCI Chart → CI 直接更新并推送 `root/baseline-gitops` 的 `test` 配置（`values/test/` & `apps/test/`）→ **GitLab Webhook 立即触发 Argo CD 自动同步部署到 `baseline-test`**。
  - **`git push origin master`（保护分支，如合并 `dev -> master`）**：自动触发 CI → 校验并推送/复用制品 `@sha256` 与 OCI Chart → CI 更新并推送 `root/baseline-gitops` 的 `prod` 配置（`values/prod/` & `apps/prod/`）→ **GitLab Webhook 触发 Argo CD 自动同步至 `baseline-prod`，由 Argo Rollouts 自动启动金丝雀发布（切流至 10% 并暂停等待验收）**。
  - **`git push origin feature/*`（非保护分支）**：无发布凭据，禁止推送制品或修改 GitOps。

#### 2B. Demo 前后端分离项目（`baseline-java/` & `baseline-spa/`）
- **后端（Spring Boot 4.2.0 + JDK 25）**：
  - `GET /api/version` 返回 `version`、`commit`、`podName`；
  - `POST /api/checks/postgres`（Flyway 迁移 `app_migrate` + 运行 `app_runtime` 主写/HNSW/备读/TLS）、`POST /api/checks/redis`（Cluster+TLS+ACL 跨槽与回源）、`POST /api/checks/rabbitmq`（AMQPS confirm/manual ack/幂等/DLQ）。
- **前端（Vite + TypeScript + React）**：
  - 非 root Nginx + 运行期 `config.js` + `try_files` 深层路由；页面直观展示后端 `version`/`podName` 及 PG/Redis/RabbitMQ 检查结果。
- **Helm Chart 升级支持 Argo Rollouts**：
  - `test` 环境使用标准 `Deployment`（快速全量同步）；
  - `prod` 环境将 `baseline-java`（以及按需 `baseline-spa`）切换为 `argoproj.io/v1alpha1` **`Rollout`**，配置 `canary` 策略：
    - `stableService`：`baseline-java-stable` / `canaryService`：`baseline-java-canary`；
    - `trafficRouting.plugins["argoproj-labs/gatewayAPI"]` 绑定 `baseline-prod` 的 `HTTPRoute`；
    - 默认渐进步骤：`setWeight: 10` → `pause: {}` → `setWeight: 50` → `pause: {}`（promote 后自动全量 100% 并缩容旧 ReplicaSet）。

#### 2C. GitOps 仓库、Webhook 与环境底座（`root/baseline-gitops`）
- 初始化 `root/baseline-gitops`，为 Argo CD 配置 **GitLab Webhook**（`https://argocd.k8s.internal.egon.top/api/webhook` 或内部 Service webhook，带共享 secret + 内网 CA），实现 `git push` 后秒级触发同步；
- 开启 `baseline-test` 与 `baseline-prod` Application 的 `automated` 自动同步（`prune: false`）；
- 创建 `baseline-test` / `baseline-prod` 命名空间（PSA `restricted`、配额、NetworkPolicy 严格隔离 test/prod、数据访问标签 `access.platform-data.egon.top/<实例>: "true"`、受控 Secret）、Gateway listener/HTTPRoute 及内网 DNS。

---

### Wave 3：端到端双分支自动触发与 Argo Rollouts 金丝雀验收（主 Agent 串行）

#### Step 3.1：`git push dev` → 全自动部署 `baseline-test`（`v1`）
1. 修改 `baseline-java` 与 `baseline-spa` 版本为 `v1`，执行真实 **`git push origin dev`**（不手工点按钮）。
2. 验证链路自动串联：GitLab CI 自动触发 → Nexus 拉依赖 → BuildKit 推 Harbor 拿 `@sha256` → 推 OCI Chart → 自动推送 `root/baseline-gitops` → Webhook 触发 Argo CD 自动同步 `baseline-test` 至 `Synced/Healthy`。
3. 验收 `https://baseline-test.k8s.internal.egon.top/`：页面与 `/api/version` 返回 `v1`，PG/Redis/RabbitMQ（含 `verify-dlq test`）全部通过，跨环境访问 `data-prod` 被拒绝。

#### Step 3.2：`git push master` → 自动部署 `baseline-prod` 基线（`v1`）
1. 将 `dev` 合并到 `master` 并执行 **`git push origin master`**。
2. 验证 CI 自动构建推送并触发 Argo CD 同步 `baseline-prod` 完成 `v1` 首次全量上线（`Rollout` 状态 `Healthy`，权重 `100/0`），复验 `https://baseline-prod.k8s.internal.egon.top/` 与 `data-prod` 全链路读写及隔离。

#### Step 3.3：`v2` `dev -> test` 全自动 + `master -> prod` Argo Rollouts 金丝雀发布
1. **推送 `v2` 到 `dev`**：提交 `v2` 变更并 `git push origin dev` → 确认自动部署至 `baseline-test` 且 `v2` 功能正常。
2. **合并并推送 `v2` 到 `master`（自动触发 10% 金丝雀）**：
   - `git push origin master` → 自动触发 CI → 自动更新 GitOps → Webhook 触发 Argo CD 同步 `baseline-prod`；
   - 观察 **Argo Rollouts 自动拉起 `v2` canary Pod 并自动改写 Cilium `HTTPRoute` 权重为 `90 / 10`**，状态进入 `Paused`；
   - 连续发起 100 次 `GET https://baseline-prod.k8s.internal.egon.top/api/version`，验证约 90% 命中 `v1`、10% 命中 `v2`，零 5xx，数据读写正常。
3. **推进至 50% 灰度**：
   - 执行 `kubectl argo rollouts promote <rollout> -n baseline-prod`（或在 Argo CD UI 点击 Resume）；
   - 验证 `HTTPRoute` 自动切为 `50 / 50`，100 次抽样约 50/50 分布且零错误。
4. **全量晋级 `v2`**：
   - 再次 `promote`，验证 `Rollout` 进入 `Healthy`，`HTTPRoute` 恢复 `100 / 0`，100% 请求命中 `v2`，旧 `v1` Pod 优雅回收。

#### Step 3.4：金丝雀异常 `abort` 自动回滚演练（`v3`）
1. 推送 `v3` 到 `master` 触发 10% 金丝雀并暂停在 `Paused`；
2. 执行 `kubectl argo rollouts abort <rollout> -n baseline-prod`（随后通过 `git revert` 对齐 GitOps 期望状态）；
3. 验证 Argo Rollouts **秒级将 `HTTPRoute` 权重切回 `100 / 0`（全部回到 `v2`）并回收 `v3` canary Pod**，全程零 5xx、数据链路正常。

#### Step 3.5：非保护分支负向验证
- 执行 `git push origin feature/unprotected-test`，确认无法取得 Harbor/GitOps 发布凭据，不会触发制品推送或集群变更。

---

## 4. 最终验收标准与精简归档

完成后在 [pveprod/11-delivery-platform/records/](./) 归档一份精简交付记录（只留有价值内容），包含：
1. **平台访问与验收**：`https://argocd.k8s.internal.egon.top/` UI/CLI 验收、Argo Rollouts + Gateway API 插件就绪状态、Runner + Rootless BuildKit 烟测结论；明确核对第 10 步数据服务未被接管且健康无变动。
2. **双分支自动触发与追踪链**：`git push dev` → `test` 与 `git push master` → `prod` 的端到端自动触发记录（commit ↔ CI pipeline ↔ Harbor `@sha256` ↔ OCI Chart Digest ↔ GitOps commit ↔ Argo CD Webhook 同步）。
3. **隔离与灰度实测数据**：`test`/`prod` 分别读写 `data-test`/`data-prod` 及跨环境拒绝结论；Argo Rollouts `10%` → `50%` → `100%` 的 100 次抽样统计，以及 `v3` `abort` 自动回滚的实测结果。
