# 业务准入与内网 TLS 轮换

在 `admin` 由 `ops` 操作。脚本固定核对 ProdPVE92 集群 UID，使用 `/home/ops/.kube/pveprod-07-04.conf`。

## 部署与复验

```bash
python3 -B security/admission.py render
python3 -B security/admission.py preflight
python3 -B security/admission.py apply
python3 -B security/admission.py verify
python3 -B security/admission.py verify-opt-in
```

- 三个原生 VAP 分别校验 Pod、工作负载模板和 CronJob 模板。每个策略固定覆盖 `baseline-test`、`baseline-prod`，并单独覆盖带 `security.egon.top/business-workload=true` 标签的命名空间。默认业务标签不包含第 10 步数据命名空间。Pod 策略也覆盖临时容器和原地资源调整子资源。
- 镜像必须为 `harbor.k8s.internal.egon.top/` 下有效的 SHA-256 摘要引用，`:latest` 不可用。容器和 init 容器均需正数 CPU、内存请求。禁止特权、宿主网络/PID/IPC、hostPath。临时容器无法声明请求，因此在受控命名空间中禁止。
- 工作负载模板直接校验作者声明的资源请求。Pod 准入检查 APIServer 送入 CEL 的有效请求，并拒绝由 LimitRanger 补入 CPU 或内存请求的创建。裸 Pod 如果仅声明 limits，Kubernetes 会在调用准入前将这些值复制为同值 requests，CEL 收到的是已有资源预约的对象。 [Pod 默认行为](https://github.com/kubernetes/kubernetes/blob/v1.35.10/pkg/apis/core/v1/defaults.go#L154)
- 验收使用服务端 dry-run 克隆两环境的 6 份实际 Deployment、Rollout 和迁移 Job 模板，并对原模板执行无变更更新，均通过。CronJob 模板正反例通过。公网仓库、伪造域名、缺失摘要、`:latest`、init 公网镜像、缺少资源声明、临时容器均被 CEL 拒绝。五种宿主权限违规 Pod 由 PSA 拒绝，同规格 Deployment 模板由 CEL 拒绝。实体测试命名空间验证加标签前后匹配差异，Pod 请求全部为服务端 dry-run。验收后已删除该测试命名空间。七个 Argo CD Application 同步、健康，第 10 步快照哈希保持一致。

故障回退先撤回对应 `ValidatingAdmissionPolicyBinding`。保留未绑定的策略定义用于复查，随后运行上述 dry-run 验证再恢复绑定。两套 Baseline 的 PSA 始终为 `restricted`。

## 共享叶证书更新

更新对象为 `cnpl-0801/stage11-baseline-tls`。脚本先确认两个 Baseline HTTPS listener 是该 Secret 的唯一 Gateway 引用。新叶证书由现有内部 CA 签发，包含原有两个 DNS SAN 和 Gateway VIP `172.22.92.201`。Secret 更新受 UID 和 resourceVersion 双条件约束。

```bash
python3 -B security/rotate-baseline-tls.py --apply \
  --collector ../modules/observability/notification/tls_probes.py
```

脚本将 Stage 12 Watchdog 探针增加 `cnpl_tls_certificate_info{target,serial}`，并继续输出到期时间、剩余天数和校验状态。更新前确认旧证书在两域名的 HTTPS 和 Prometheus 上一致。更新过程中为每个域名连续发起独立严格 TLS 请求，验证 `/api/version`，并等待监控的序列号及到期时间和真实证书一致。若 HTTPS、监控或 Secret 检查失败，仅在同一 UID 的 Secret 仍持有本次新数据时回退原证书。临时签发材料在 admin 受控目录内使用并清理。复验日志只有证书序列号、时间戳和 HTTP 聚合计数。

admin 现场证据位于 `~/.local/state/cnpl/pveprod-13-security/` 的 `admission.log`、`admission-opt-in.log` 与 `rotation.log`。

### 2026-11-26 现场结果（AST）

| 检查 | 实测 |
| --- | --- |
| Secret 与 Gateway | 11:30:34 更新同一 Secret，11:30:37 两个 listener 已连续提供新叶证书 |
| HTTPS 连续性 | 每个域名各 1,450 次 HTTP 200，合计 2,900 次，采样窗口各 300.83 秒，零 5xx、TLS 或连接错误 |
| Stage 12 监控 | 11:35:30 从 Prometheus 回读两个域名的新序列号 `1DC50B7201EFB39695B10EDFCF7AAFD1` 和新到期时间 `1866987003`，两者与实际入口证书一致 |
