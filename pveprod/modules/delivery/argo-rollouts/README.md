# Argo Rollouts

在登记的 admin VM 上使用 `ops` 执行。入口核对主集群 UID 和生产验证命名空间标签，按 [OCI 和镜像摘要锁](materials.lock.json) 从 Harbor 拉取物料。

```bash
../artifacts/install-rollouts-cli
./stage install
./stage verify
```

控制器在 `argo-rollouts` 命名空间运行，两个副本分布在 `infra01` 和 `infra02`，通过专用 Lease 选举。命名空间执行 restricted PSA。控制器通过 `--namespaced --namespace=baseline-prod` 限定监听范围，出站只访问 Kubernetes API。安装入口使用 Helm 维护 CRD，CRD 带保留注解。

Gateway API 插件由 Harbor 锁定的 init 镜像复制到共享卷，配置指向 `file:///opt/traffic-plugins/rollouts-plugin-trafficrouter-gatewayapi`。控制器账号只可读取和更新 `baseline-prod/baseline-java` 与 `baseline-prod/baseline-spa` 两条 HTTPRoute。应用为每个 Rollout 声明显式 route 名称，使用插件键 `argoproj-labs/gatewayAPI`。

admin 使用发布锁中的 `kubectl-argo-rollouts` 插件检查状态、推进或中止发布。

```bash
kubectl argo rollouts version --short
kubectl argo rollouts get rollout baseline-java -n baseline-prod
```

验证时核对发布对象和实际入口流量。推进或中止后，用 GitOps 声明保留最终期望版本。
