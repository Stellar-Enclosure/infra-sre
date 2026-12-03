# 第 11 阶段交付平台与金丝雀发布实测 · 2026-11-26

[执行计划](PLAN.md) · [制品锁与复核入口](../../modules/delivery/artifacts/README.md) · [Rollouts 安装](../../modules/delivery/argo-rollouts/README.md)

## 交付结果

测试和生产均运行 **Demo v2**。保护分支 `dev` 的真实推送自动部署 `baseline-test`，保护分支 `master` 的真实推送自动部署 `baseline-prod` 并启动金丝雀。生产 Java 和 SPA 两个 Rollout 均为 `Healthy`，各有两个 Ready 副本。七个 Demo Argo CD Application 均为 `Synced / Healthy`，自动同步保持 `prune: false`。

| 对象 | 现网验收 |
| --- | --- |
| [Argo CD](https://argocd.k8s.internal.egon.top/) | `v3.6.3`，Chart `10.19.1`。内网 DNS `172.22.92.11` 指向 Gateway VIP `172.22.92.201`。admin 和管理 VPN 严格 TLS HTTPS 200，gRPC-Web CLI 登录与 Java 日志流通过，`worker01` 访问返回 403。 |
| Argo Rollouts | `v1.10.2`，Chart `2.43.12`，两副本在 `infra01/02` 就绪。Gateway API 插件 `v0.18.0` 从 Harbor 摘要锁定镜像复制到本地加载。控制器只监听 `baseline-prod`，只能读取及更新其中两条 Demo HTTPRoute。admin 的 CLI 已用同版本制品验证。 |
| GitLab Runner / BuildKit | Runner `19.5.4`，保护 Runner ID `1`，重型任务并发 1。严格 TLS 下冷缓存实读 Nexus Maven/npm，Rootless BuildKit 推 Harbor 获取 `sha256:8aa21624546d18178b787b3e710278f5755ce1af7fc7837cb0fd1ae5673eafa3`，公网基镜由源策略拒绝。[正向流水线 13](https://gitlab.svc.internal.egon.top/root/stage11-ci-smoke/-/pipelines/13) · [负向流水线 14](https://gitlab.svc.internal.egon.top/root/stage11-ci-smoke/-/pipelines/14) |
| Webhook | 私有 `root/baseline-gitops` 推送经 admin 上的 TLS 中继到 Argo CD，入口仅接受 GitLab VM 的 Demo `main` 推送及匹配的共享密钥。下表的 10 次 GitOps 提交和回退提交均有 Argo HTTP 200 回执。两段 TLS 均经内部 CA 校验。 |

第 10 阶段仅作为业务依赖。前后只读快照完全一致，覆盖 **7 数据 CR、40 对 PVC/PV、42 运行 Pod、10 Deployment 和 6 StatefulSet**，并核对 spec、UID 和 Pod 重启计数。快照 SHA-256 为 `b74eaa843d4ed1f2b068378011fff8e6a3ac3100bf4412de967c4bf1e0c5925c`。Argo CD 中无第 10 步的数据管理 Application 或 AppProject，三个数据面板严格 TLS 均返回 200。三台 storage 节点保留 `NoSchedule` 污点，交付平台和 Demo Pod 均未调度到 storage。

## 自动发布追踪

| 版本 | 源码提交 | 真实 push 流水线 | Harbor 镜像摘要 | OCI Chart 版本与摘要 | GitOps 提交 |
| --- | --- | --- | --- | --- | --- |
| v1 Java | [`b37b7becd6a2`](https://gitlab.svc.internal.egon.top/root/baseline-java/-/commit/b37b7becd6a2250ccfa99e473241576033f77a58) | [test 15](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/15) / [prod 17](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/17) | `sha256:bd3725a236968b6c2f566a381bead532d1f98e0cebc792064a2e2aabbf4f6e73` | `0.1.3`<br>`sha256:2962196a101b7ae295e8a3ca146185a4fc45b3988595b4907d35f0509ff3ff46` | [test f6209fd0](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/f6209fd0f94b6c4a84010a425f4bf3827b44cbdf) / [prod eb29c516](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/eb29c51614ec116a1897b951b3066c4326c5a62a) |
| v1 SPA | [`03192cebca60`](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/commit/03192cebca60a9913ef0bc81048885987e634937) | [test 16](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/pipelines/16) / [prod 18](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/pipelines/18) | `sha256:0a3eebf67d5f1c20ea1926847a90c5ca58d2635cd77c65a3ff6091c37cc8840f` | `0.1.2`<br>`sha256:ff543b9c925cc727273bdbb4e38a5a1872df4b29baa7474183eddc40446b2f95` | [test d740ca45](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/d740ca4571d4d3cab84f4882a7acb3ee30c43b40) / [prod 37b5a1b9](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/37b5a1b980b857b86a4059da6fece3b8a418c1de) |
| v2 Java | [`0a4bf7f216a3`](https://gitlab.svc.internal.egon.top/root/baseline-java/-/commit/0a4bf7f216a38ce21594643cc59089d1ac5ca472) | [test 19](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/19) / [prod 22](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/22) | `sha256:814d3f178dbace489a3688b87beb4c9eb356ca45c9286e5ebfed69ace03749ba` | `0.1.5`<br>`sha256:872a41577689f9cd9b6adfcae978620f0b173519138a1975631114dba516f58b` | [test a4d251fc](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/a4d251fc3c8b6c38b8281ceb9b8a92c3dd6cc533) / [prod 1c5dc052](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/1c5dc052e005398177383af90000b966ac1db319) |
| v2 SPA | [`8d3c05aada8c`](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/commit/8d3c05aada8cf2576431fdf5d67e6ae8fcd7fcd3) | [test 21](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/pipelines/21) / [prod 23](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/pipelines/23) | `sha256:a89b8a23e6f3aa98f5fd5b46bc0d18d2514209021b248f4de1d1fc50fe4c3572` | `0.1.5`<br>`sha256:37727154d1fb4fc67fc82a7e447d0b8c17d9cc0031a21439fa68159af202be65` | [test 113c1f46](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/113c1f4646afb5d6e96f76cc778697526af23c5c) / [prod b0216bc3](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/b0216bc3be15c962d7fe7defd1a07c06b1ee0783) |
| v3 Java | [`09d18fa24bb4`](https://gitlab.svc.internal.egon.top/root/baseline-java/-/commit/09d18fa24bb49efc9f24eabe64ac67d28ced386d) | [prod 24](https://gitlab.svc.internal.egon.top/root/baseline-java/-/pipelines/24) | `sha256:f00f1cf15c733bfa53bfbc4828d75404f936f2f695c62d109771eb57f279ca28` | `0.1.7`<br>`sha256:6d3a29358d5c9aef592014ec5b7382e4634813b9b6c4b80f933a38f82485c560` | [prod 08691bb8](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/08691bb878f7a47adf693c1f78a06aec16a07f3d) |
| v3 SPA | [`4facf53c8898`](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/commit/4facf53c8898f8a952300b1013933ac11975fd44) | [prod 25](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/pipelines/25) | `sha256:f14416bfd42342455d86572a34ca15907d2d0ad4524c87f72e9ae4aa5215903e` | `0.1.7`<br>`sha256:b0bda9ec5c51d0aa2cad35cc95bb34a1920330a746dca14cb02e869eed617fd3` | [prod 5bdbab00](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/5bdbab00424eda24545afb5391bae47f38eea4c6) |

v1 和 v2 的 `master` 流水线复用了同源码提交在 test 验证过的镜像和 Chart 摘要。v3 只从 `master` 构建，用于中止演练。六份镜像的 Harbor Trivy 扫描均为 `Success`，最高严重级别均为 `Medium`。

## 金丝雀实测

每行分别对生产 `GET /api/version` 与 SPA `GET /config.js` 各发出 100 次独立请求，分布按旧版 / 新版统计。

| 阶段 | 两条 HTTPRoute 稳定 / 金丝雀权重 | API 旧版 / 新版 | SPA 旧版 / 新版 | 5xx |
| --- | --- | --- | --- | --- |
| v2 10% 暂停 | 90 / 10 | 93 / 7 | 88 / 12 | 0 |
| v2 50% 暂停 | 50 / 50 | 49 / 51 | 48 / 52 | 0 |
| v2 全量晋级 | 100 / 0（v2 成为稳定版） | 0 / 100 | 0 / 100 | 0 |
| v3 10% 暂停 | 90 / 10 | 92 / 8 | 92 / 8 | 0 |
| v3 中止并回退 | 100 / 0（稳定版 v2） | 100 / 0 | 100 / 0 | 0 |

两次 `promote` 完成 v2 晋级，v1 ReplicaSet 最终缩至 0。对两套 v3 Rollout 执行 `abort` 后，路由对象权重在 **0.342 秒**内观测到 100/0，连续观测的 **56 次** API 请求均成功，切换后稳定观察窗口的 26 次均为 v2。随后对两次 v3 发布的 GitOps 提交执行 `git revert`，推送 [回退提交 `d50182c5`](https://gitlab.svc.internal.egon.top/root/baseline-gitops/-/commit/d50182c57a6b860809d0c9fa76357cba0afd361a)，Argo CD 自动恢复 v2 声明。v3 ReplicaSet 均已缩至 0。两个源码仓库的 `master` 保留 v3 演练提交，最终环境版本以 GitOps 回退提交为准。

## 数据、隔离和发布凭据

- [测试 Demo](https://baseline-test.k8s.internal.egon.top/) 与 [生产 Demo](https://baseline-prod.k8s.internal.egon.top/) 的深层路由、静态 404、缓存头、同源 API 和多副本均通过。测试 v2 的 Deployment 交替刚结束时观察到一次深层刷新 503。端点收敛后连续 20 次刷新及完整业务检查通过，再晋级生产。
- v1 的测试、生产及回退后的生产通过 PG TLS 1.3、事务写入、HNSW 向量查询与备库读回。Redis 验证不同分片、TTL、定向清除后回源及越权键拒绝。RabbitMQ 验证确认、mandatory 返回、提交后确认、两次投递一次副作用，并通过 `verify-dlq` 回读 `x-death` 的来源队列和拒绝原因。v2 Java canary 副本也单独通过三项数据检查。
- 两个环境分别通过同环境三个数据端点，跨环境的数据端点与 Java Service 双向拒绝。同环境 Pod 缺少授权标签时访问数据端点也被拒绝。
- 实际推送 `feature/unprotected-test` 后，[Java 26 / 任务 75](https://gitlab.svc.internal.egon.top/root/baseline-java/-/jobs/75) 和 [SPA 27 / 任务 76](https://gitlab.svc.internal.egon.top/root/baseline-spa/-/jobs/76) 均只运行凭据检查。五项保护变量及 Kubernetes ServiceAccount token 未注入，两笔提交的 Harbor 镜像标签均返回 404，GitOps HEAD 与生产 Rollout UID、generation、镜像保持一致。隔离 Runner ID `2` 恢复暂停并只关联烟测项目，临时 PAT 撤销后验证 HTTP 401。

admin 上的逐项原始证据保存在 `/home/ops/.local/state/cnpl/pveprod-11-automated/`。此记录只包含提交、摘要和验收结果。
