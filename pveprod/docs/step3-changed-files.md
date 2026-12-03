# 修改内容索引

完整旧→新文件映射及前后 SHA-256/权限见 [step3-file-map.json](step3-file-map.json)。本表只列保留文件中内容发生变化的项目；其他原文件只移动或原位保留，字节一致。文档变更包含修复原已失效的 arch/plan 链接和章节锚点，不改写历史 JSON/TSV/TXT。

| 旧文件 | 新文件 | 修改原因 |
| --- | --- | --- |
| `01-pve-host/README.md` | `modules/host-network/host.md` | documentation link, source command and current-layout navigation updates |
| `01-pve-host/records/2026-11-24.md` | `records/01-pve-host/2026-11-24.md` | documentation link, source command and current-layout navigation updates |
| `02-private-network/README.md` | `modules/host-network/README.md` | documentation link, source command and current-layout navigation updates |
| `02-private-network/egress/fetch-clash-config.sh` | `modules/host-network/egress/fetch-clash-config.sh` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `03-rocky-template/README.md` | `modules/vm-foundation/rocky-template.md` | documentation link, source command and current-layout navigation updates |
| `03-rocky-template/records/2026-11-24.md` | `records/03-rocky-template/2026-11-24.md` | documentation link, source command and current-layout navigation updates |
| `04-admin-bootstrap/README.md` | `modules/vm-foundation/admin-bootstrap.md` | documentation link, source command and current-layout navigation updates |
| `04-admin-bootstrap/records/2026-11-24.md` | `records/04-admin-bootstrap/2026-11-24.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/README.md` | `modules/vm-foundation/provisioning.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-24-01-dns.md` | `records/05-vm-provisioning/2026-11-24-01-dns.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-24-02-gitlab.md` | `records/05-vm-provisioning/2026-11-24-02-gitlab.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-24-preflight.md` | `records/05-vm-provisioning/2026-11-24-preflight.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-25-01-dns-ntp-service.md` | `records/05-vm-provisioning/2026-11-25-01-dns-ntp-service.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-25-02-internal-ca.md` | `records/05-vm-provisioning/2026-11-25-02-internal-ca.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-25-03-gitlab-service.md` | `records/05-vm-provisioning/2026-11-25-03-gitlab-service.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-25-04-nexus.md` | `records/05-vm-provisioning/2026-11-25-04-nexus.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-25-05-harbor.md` | `records/05-vm-provisioning/2026-11-25-05-harbor.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-25-06-backup-restore.md` | `records/05-vm-provisioning/2026-11-25-06-backup-restore.md` | documentation link, source command and current-layout navigation updates |
| `05-vm-provisioning/records/2026-11-25-artifact-sources.md` | `records/05-vm-provisioning/2026-11-25-artifact-sources.md` | documentation link, source command and current-layout navigation updates |
| `06-foundation-services/README.md` | `modules/vm-foundation/services.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/07-04/README.md` | `modules/kubernetes/control-plane/README.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/07-04/access/cluster-access.py` | `modules/kubernetes/control-plane/access/cluster-access.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `07-node-baseline/07-04/checks/cluster.py` | `modules/kubernetes/control-plane/checks/cluster.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `07-node-baseline/07-04/helm/README.md` | `modules/kubernetes/control-plane/helm/README.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/07-04/helm/releases.py` | `modules/kubernetes/control-plane/helm/releases.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `07-node-baseline/07-04/learning/setup.py` | `drills/rancher-fleet-learning/setup.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `07-node-baseline/07-04/run-07-04` | `modules/kubernetes/control-plane/run-07-04` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `07-node-baseline/07-05/README.md` | `modules/storage-data/csi/README.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/07-05/storage.py` | `modules/storage-data/csi/storage.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `07-node-baseline/07-06/README.md` | `modules/kubernetes/metallb/README.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/07-06/metallb.py` | `modules/kubernetes/metallb/metallb.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `07-node-baseline/README.md` | `modules/kubernetes/README.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/records/2026-11-25-07-01-k8s-vms.md` | `records/07-node-baseline/2026-11-25-07-01-k8s-vms.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/records/2026-11-25-07-02-k8s-node-cri.md` | `records/07-node-baseline/2026-11-25-07-02-k8s-node-cri.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/records/2026-11-25-07-03-cephadm.md` | `records/07-node-baseline/2026-11-25-07-03-cephadm.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/records/2026-11-25-07-04-delivery.md` | `records/07-node-baseline/2026-11-25-07-04-delivery.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/records/2026-11-25-07-04-kubernetes.md` | `records/07-node-baseline/2026-11-25-07-04-kubernetes.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/records/2026-11-25-07-05-ceph-csi.md` | `records/07-node-baseline/2026-11-25-07-05-ceph-csi.md` | documentation link, source command and current-layout navigation updates |
| `07-node-baseline/records/2026-11-25-07-06-metallb.md` | `records/07-node-baseline/2026-11-25-07-06-metallb.md` | documentation link, source command and current-layout navigation updates |
| `08-kubernetes/README.md` | `modules/gateway/bootstrap.md` | documentation link, source command and current-layout navigation updates |
| `08-kubernetes/check-gateway.py` | `modules/gateway/check-gateway.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `08-kubernetes/check-s3-independence` | `drills/check-s3-independence` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `08-kubernetes/records/2026-11-25-08-gateway-rgw.md` | `records/08-kubernetes/2026-11-25-08-gateway-rgw.md` | documentation link, source command and current-layout navigation updates |
| `08-kubernetes/rgw-s3.py` | `modules/storage-data/rgw-s3.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `09-network-and-gateway/README.md` | `modules/gateway/README.md` | documentation link, source command and current-layout navigation updates |
| `09-network-and-gateway/records/2026-11-25-09-management-gateway.md` | `records/09-network-and-gateway/2026-11-25-09-management-gateway.md` | documentation link, source command and current-layout navigation updates |
| `09-network-and-gateway/records/2026-11-26-09-panel-cutover.md` | `records/09-network-and-gateway/2026-11-26-09-panel-cutover.md` | documentation link, source command and current-layout navigation updates |
| `10-storage-and-data/README.md` | `modules/storage-data/README.md` | documentation link, source command and current-layout navigation updates |
| `10-storage-and-data/pg-tunnel` | `modules/storage-data/pg-tunnel` | legacy source process identification and command-lock guard |
| `10-storage-and-data/records/2026-11-26-10-stateful-data.md` | `records/10-storage-and-data/2026-11-26-10-stateful-data.md` | documentation link, source command and current-layout navigation updates |
| `11-delivery-platform/APPLICATION-ONBOARDING.md` | `modules/delivery/APPLICATION-ONBOARDING.md` | documentation link, source command and current-layout navigation updates |
| `11-delivery-platform/PLAN.md` | `records/11-delivery-platform/PLAN.md` | documentation link, source command and current-layout navigation updates |
| `11-delivery-platform/README.md` | `modules/delivery/README.md` | documentation link, source command and current-layout navigation updates |
| `11-delivery-platform/artifacts/README.md` | `modules/delivery/artifacts/README.md` | documentation link, source command and current-layout navigation updates |
| `11-delivery-platform/baseline-java/README.md` | `modules/delivery/baseline-java/README.md` | documentation link, source command and current-layout navigation updates |
| `11-delivery-platform/records/2026-11-26-11-delivery-canary.md` | `records/11-delivery-platform/2026-11-26-11-delivery-canary.md` | documentation link, source command and current-layout navigation updates |
| `12-observability/PLAN.md` | `records/12-observability/PLAN.md` | documentation link, source command and current-layout navigation updates |
| `12-observability/README.md` | `modules/observability/README.md` | documentation link, source command and current-layout navigation updates |
| `12-observability/delivery/reconcile.py` | `modules/observability/delivery/reconcile.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `12-observability/demo-otel/README.md` | `modules/observability/demo-otel/README.md` | documentation link, source command and current-layout navigation updates |
| `12-observability/host-alloy/README.md` | `modules/observability/host-alloy/README.md` | documentation link, source command and current-layout navigation updates |
| `12-observability/notification/telegram.py` | `modules/observability/notification/telegram.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `12-observability/prometheus/README.md` | `modules/observability/prometheus/README.md` | documentation link, source command and current-layout navigation updates |
| `12-observability/prometheus/assemble-rules.py` | `modules/observability/prometheus/assemble-rules.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `12-observability/records/2026-11-26-12-observability.md` | `records/12-observability/2026-11-26-12-observability.md` | documentation link, source command and current-layout navigation updates |
| `13-security-and-recovery/PLAN.md` | `records/13-security-and-recovery/PLAN.md` | documentation link, source command and current-layout navigation updates |
| `13-security-and-recovery/README.md` | `modules/security-dr/README.md` | documentation link, source command and current-layout navigation updates |
| `13-security-and-recovery/audit/README.md` | `modules/security-dr/audit/README.md` | documentation link, source command and current-layout navigation updates |
| `13-security-and-recovery/audit/retire-rancher-bootstrap-admin.py` | `modules/security-dr/audit/retire-rancher-bootstrap-admin.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `13-security-and-recovery/dr-backup/backup.py` | `modules/security-dr/dr-backup/backup.py` | strict dual-layout artifact archive collection/verification and sibling installation |
| `13-security-and-recovery/dr-backup/deploy` | `modules/security-dr/dr-backup/deploy` | strict dual-layout artifact archive collection/verification and sibling installation |
| `13-security-and-recovery/dr-backup/install-admin` | `modules/security-dr/dr-backup/install-admin` | strict dual-layout artifact archive collection/verification and sibling installation |
| `13-security-and-recovery/monitoring/README.md` | `modules/security-dr/monitoring/README.md` | documentation link, source command and current-layout navigation updates |
| `13-security-and-recovery/monitoring/install-rules` | `modules/security-dr/monitoring/install-rules` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `13-security-and-recovery/records/2026-11-26-13-security-and-recovery.md` | `records/13-security-and-recovery/2026-11-26-13-security-and-recovery.md` | documentation link, source command and current-layout navigation updates |
| `13-security-and-recovery/security/README.md` | `modules/security-dr/security/README.md` | documentation link, source command and current-layout navigation updates |
| `13-security-and-recovery/velero/alloy.py` | `modules/security-dr/velero/alloy.py` | cross-module source/ancestor resolution; original live target identifiers preserved |
| `Makefile` | `Makefile` | module path delegation and expanded offline validation |
| `README.md` | `README.md` | documentation link, source command and current-layout navigation updates |
| `RUNBOOK.md` | `RUNBOOK.md` | documentation link, source command and current-layout navigation updates |
| `SELECTIONS.md` | `SELECTIONS.md` | documentation link, source command and current-layout navigation updates |
| `UPGRADE.md` | `UPGRADE.md` | documentation link, source command and current-layout navigation updates |
| `ansible/playbooks/k8s-access-dns.yml` | `ansible/playbooks/k8s-access-dns.yml` | source inputs changed to modules paths; installed targets unchanged |
| `docs/step2-report.md` | `docs/step2-report.md` | documentation link, source command and current-layout navigation updates |
| `docs/step3-migration-preview.md` | `docs/step3-migration-preview.md` | documentation link, source command and current-layout navigation updates |
| `inventory/host.yaml` | `inventory/host.yaml` | historical record reference comment only; inventory values unchanged |
| `lib/paths.py` | `lib/paths.py` | module path delegation and expanded offline validation |
| `ops/README.md` | `ops/README.md` | documentation link, source command and current-layout navigation updates |
| `ops/dr-status.py` | `ops/dr-status.py` | module path delegation and expanded offline validation |
| `ops/pg-tunnel.py` | `ops/pg-tunnel.py` | module path delegation and expanded offline validation |
| `ops/retire-baseline.py` | `ops/retire-baseline.py` | module path delegation and expanded offline validation |
| `ops/rotate-tls.py` | `ops/rotate-tls.py` | module path delegation and expanded offline validation |
| `tests/run_offline.py` | `tests/run_offline.py` | module path delegation and expanded offline validation |
| `tests/test_lib_paths.py` | `tests/test_lib_paths.py` | module path delegation and expanded offline validation |
| `tests/test_ops_adapters.py` | `tests/test_ops_adapters.py` | module path delegation and expanded offline validation |

共 95 个保留文件内容变化；另外两份已授权淘汰的临时跳转桩见完整映射。所有原文件的模式保持不变。
