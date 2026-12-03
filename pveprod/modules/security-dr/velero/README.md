# Velero 每日声明备份与隔离恢复

Velero 在 `velero` 命名空间运行，采用锁定的 Helm Chart 12.2.5、Velero v1.18.2 和 AWS 插件 v1.14.4。当前控制器通过命名空间内的最小角色读取 `argocd`、`observability` 白名单资源。Pod 强制 restricted PSA、配额、默认拒绝策略和 `infra01/02`、`worker01/02` 四台节点亲和。备份范围排除 Secret、Pod、Job、PVC、PV 及第 10 步数据服务，数据恢复通过原责任组件完成。

**当前目标**为 `https://s3.svc.internal.egon.top` 上的 `cnpl-13-velero` 专用桶，按路径样式连接并严格校验 CA。此模拟异机目标与运行集群共用 PVE/SSD 故障域。配置单独保存在 `admin:/home/ops/.cnpl-secrets/stage13-velero-target.json`（`0600`），由 [target.example.json](target.example.json) 初始化。运行凭据放在配置引用的 `0600` 文件与受控 Secret 中。

## 每日生成及回收

- `Schedule/cnpl-stage13-daily` 每天 03:00 AST 创建备份。Schedule 对备份对象不设 OwnerReference。控制器使用 `--disable-controllers=gc,backup-repo`。TTL 登记为 365 日，内建 TTL GC 和 S3 生命周期过期均关闭。
- 回收器只识别登记的 Schedule、名称、BSL 和元数据备份参数。新一代必须使用当前两个命名空间范围。新一代达到 `Completed` 且无错误后，回收器通过 Velero 签发的短时 DownloadRequest 从指定 HTTPS 主机、指定对象路径独立读取归档，检查 gzip CRC、资源 JSON、对象总数和 Argo CD、Prometheus、Grafana 的关键声明。写入持久的已验证时间及 SHA-256 后，才通过 DeleteBackupRequest 回收符合登记范围的旧代。退役前包括 baseline 的四命名空间备份只作为旧代处理。新一代失败或无法通过归档校验时保留上一已验证代。
- Stage 12 Alloy 收集 `velero` 与 `velero-retention` 两个 job。验证代际时间指标 `cnpl_stage13_velero_last_verified_timestamp_seconds` 来自 ConfigMap，控制器滚动后继续可读。使用 `cnpl_stage13_velero_retention_success` 核对结果，并在 Prometheus 查询 `velero_backup_last_status{schedule="cnpl-stage13-daily"}`。第 13 步规则由 Stage 12 Prometheus/Alertmanager 发送 Telegram。

## 执行与复验

在 `admin` 上以 `ops` 使用锁定制品和已准备的受控 S3 配置。同步本目录及相邻 `artifacts/`。同步最新 Stage 12 Alloy renderer，或使用整个仓库的相对路径：

```sh
python3 -B deploy.py
python3 -B check-retention.py
python3 -B alloy.py apply --renderer /path/to/stage12-alloy-render.py
python3 -B verify.py
```

`verify.py` 使用与 Schedule 一致的真备份模板发起两代，等待正常回收后核对集群对象和 RGW 只保留最后一代。只发起一代使用 `verify.py --backup-only`。仅下载和校验一份现有备份使用 `verify.py --read-back <Backup 名>`，并在存在对应持久记录时比对 UID、对象数和 SHA-256。当前验证不执行 Kubernetes Restore。下方隔离恢复记录对应退役前的 baseline 范围。

使用下列命令核对未暂停的 Schedule、最新状态及调度位置：

```sh
export KUBECONFIG=/home/ops/.kube/pveprod-07-04.conf
kubectl -n velero get schedules.velero.io,backups.velero.io,backupstoragelocations.velero.io
kubectl -n velero get pod -o wide
kubectl -n velero get configmap stage13-velero-retention-state -o jsonpath='{.data.timestamp}{"\n"}'
python3 -B alloy.py verify
```

重放第 12 步 Alloy 时用 `cluster-alloy/stage cluster --pg --platform --velero` 保留两个抓取端点，访问策略由本阶段的部署入口管理。

## 2026-12-01 范围迁移复验

- 11 月 29 日起 Schedule 使用 `argocd`、`observability`，每天备份为 `Completed`。旧回收器把当前范围视为超出登记，停止推进已验证代。
- 12 月 1 日 23:42 AST 按现网 Schedule 创建 `cnpl-stage13-daily-verify-20261202034219-96752d`，完成后独立下载并校验 90 项，同时确认 11 月 28 日的已验证代仍在。仅更新回收器代码 ConfigMap 和 Deployment 模板的代码摘要。23:44 AST 回收器独立校验新归档并保存验证记录，随后请求回收四个符合登记的旧代。复查集群与 RGW 只剩新代，RGW 有九个对象。Schedule 的 UID 和 spec 保持一致。23:47 AST 回收与 Schedule 成功指标均为 1，两条 Velero 告警在 Prometheus 和 Alertmanager 中均已解除。
- 本次回退快照在 `admin:/home/ops/.local/state/cnpl/velero-scope-recovery.AsBPEjul`。其中 `code.rollback.json` 与 `deployment.rollback.json` 是带当前值校验的 JSON Patch。需要恢复回收器时按此顺序恢复代码 ConfigMap 和 Deployment 摘要，等待 rollout 完成。不要回写 `state.before.json`，旧代已回收，当前已验证代记录仍需保留。

## ProdPVE92 验收记录

- 2026-11-26 11:31:34 与 11:31:56 AST 分别触发两代备份，均为 `Completed`。两代各 128 个资源，归档下载后重新核对 gzip、资源内容及 SHA-256。最新代 `cnpl-stage13-daily-verify-20261126153156-901547` 的 SHA-256 为 `f816cd7df3b5cd7c24749b900a64e0215df5b5635f838c33963da578a2e9239e`。RGW 备份前缀复查为一代九对象，旧代前缀已清空。
- `stage13-isolated-verify-36aebd` 为 `Completed`，12 个条目已处理。恢复 Java、SPA 两个 Rollout 和两个 HPA、四个 Service，三个 SPA ConfigMap 数据与现网源一致。唯一告警来自目标命名空间自动生成的 `kube-root-ca.crt`，保留了目标集群版本。生产源使用 Rollout，Deployment 数为零。目标无 Pod、PVC、Job 或 HTTPRoute。验收后删除临时命名空间。
- 两个锁定镜像工作负载均在 `infra02` 就绪。Alloy 保留 33 个原有正常 job，并回读两个新增 job 为 `up=1`。滚动重启后，已验证代时间戳仍为 `1795707117`，回收器成功指标为 1。离线回归覆盖失败、部分失败、完成后归档损坏三条路径，无一发起删除请求。

## 外部 S3 切换

1. 在外部故障域创建专用桶和最小身份，禁用对象自动过期。将新 CA 和 `0600` 凭据送至 admin 的受控目录，实测严格 TLS 和桶权限。
2. 暂停 Schedule，等待当前 Backup 结束并完成完整性验证。先复制现有最新代的整个 `stage13/backups/<backup>/` 前缀到目标桶，保留源对象。校验目标元数据及归档 SHA-256 和隔离恢复可用性。
3. 将 `stage13-velero-target.json` 原子改为新的 `endpoint`、`bucket`、`endpoint_ips`、CA 与凭据路径。物理异机目标省略 `cilium_node`，`endpoint_ips` 对应放行的 443 目标。重跑 `deploy.py`，部署前会在目标重新读取并校验最新归档，然后调整 BSL、凭据和策略。
4. 新位置 BSL 为 `Available` 后恢复 Schedule。运行 `verify.py` 检查新一代完整性校验和轮换，并单独验收当前恢复流程后，再按变更窗口撤销源桶权限。

参考 [Velero 资源过滤](https://velero.io/docs/v1.18/resource-filtering/) · [归档数据结构](https://velero.io/docs/v1.18/output-file-format/) · [备份资源删除](https://velero.io/docs/v1.18/backup-reference/)。
