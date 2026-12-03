# 冷启动与整机重建顺序

源码按功能域存放，Stage 01→13 仍表示依赖顺序。以下是计划与恢复索引，不是可直接整段执行的脚本；每步核对身份、版本/摘要、受控材料、前置可用性、证据和回退后再放行下一步。现有节点、单位名、安装路径、Harbor/S3/Kubernetes 对象名保持不变。

| 顺序 | 功能域与契约 | Ansible / 执行源入口 | 历史证据 |
| --- | --- | --- | --- |
| 01 裸机与容量 | [宿主机契约](../modules/host-network/host.md) | 手工 PVE 安装；[host 台账](../inventory/host.yaml)，本阶段无独立 Ansible 安装入口 | [01](../records/01-pve-host/) |
| 02 私网/VPN/出网 | [host-network](../modules/host-network/README.md) | [network](../modules/host-network/network/)、[egress](../modules/host-network/egress/)、[L2TP](../modules/host-network/l2tp/)、[Nginx](../modules/host-network/nginx/)；在首台 admin 前按契约准备 | 当前未发现独立 Stage 02 records；见域手册 |
| 03 模板 | [Rocky 模板](../modules/vm-foundation/rocky-template.md) | PVE 模板/Cloud-Init 手工门禁；[VM 台账](../inventory/vms.yaml) | [03](../records/03-rocky-template/) |
| 04 admin | [admin 自举](../modules/vm-foundation/admin-bootstrap.md) | [bootstrap-admin](../ansible/bootstrap-admin)、[admin.yml](../ansible/playbooks/admin.yml)、[base.yml](../ansible/playbooks/base.yml) | [04](../records/04-admin-bootstrap/) |
| 05 VM 建机 | [provisioning](../modules/vm-foundation/provisioning.md) | [Ansible 控制端入口](../ansible/ansible.cfg)、[inventory](../ansible/inventories/pveprod/)、[节点前检](../ansible/playbooks/verify-07-01.yml) | [05](../records/05-vm-provisioning/) |
| 06 基础服务 | [服务规范](../modules/vm-foundation/services.md) | [DNS](../ansible/playbooks/dns.yml)、[GitLab](../ansible/playbooks/gitlab.yml)、[Nexus](../ansible/playbooks/nexus.yml)、[Harbor](../ansible/playbooks/harbor.yml)、[备份](../ansible/playbooks/backup.yml) | [06](../records/06-foundation-services/) |
| 07 节点/Ceph/K8s/CSI/L2 | [kubernetes](../modules/kubernetes/README.md)、[CSI](../modules/storage-data/csi/README.md) | [k8s-node](../ansible/playbooks/k8s-node.yml)、[Ceph](../ansible/playbooks/ceph-cluster.yml)、[cluster bootstrap](../ansible/playbooks/k8s-cluster-bootstrap.yml)、[控制面](../modules/kubernetes/control-plane/)、[MetalLB](../modules/kubernetes/metallb/) | [07](../records/07-node-baseline/) |
| 08 初始网关与外部存储 | [Gateway bootstrap](../modules/gateway/bootstrap.md)、[RGW](../modules/storage-data/rgw-s3.py) | [enable-gateway](../modules/gateway/enable-gateway)、[storage-data-node](../ansible/playbooks/storage-data-node.yml)、[storage-data-rgw](../ansible/playbooks/storage-data-rgw.yml) | [08](../records/08-kubernetes/) |
| 09 管理/业务入口 | [gateway](../modules/gateway/README.md) | [stage-panels](../modules/gateway/stage-panels)、[k8s-access-dns](../ansible/playbooks/k8s-access-dns.yml) | [09](../records/09-network-and-gateway/) |
| 10 数据服务 | [storage-data](../modules/storage-data/README.md) | 按原 Operator/数据控制权手册；共用[storage 节点角色](../ansible/playbooks/storage-data-node.yml)，不自动重建业务数据 | [10](../records/10-storage-and-data/) |
| 11 交付 | [delivery](../modules/delivery/README.md) | [GitOps](../modules/delivery/gitops/)、[Runner](../modules/delivery/runner/README.md)、[Harbor Chart](../ansible/playbooks/harbor-helm-charts.yml)、[共享 CI](../ci/) | [11](../records/11-delivery-platform/) |
| 12 观测/自愈 | [observability](../modules/observability/README.md) | [Alloy host playbook](../ansible/playbooks/stage12-alloy-host.yml)、[cluster-alloy](../modules/observability/cluster-alloy/README.md)、[notification](../modules/observability/notification/) | [12](../records/12-observability/) |
| 13 安全/备份/恢复 | [security-dr](../modules/security-dr/README.md) | [DR](../modules/security-dr/dr-backup/README.md)、[Velero](../modules/security-dr/velero/README.md)、[维护](../modules/security-dr/maintenance/README.md)，沿用受控 admin 身份 | [13](../records/13-security-and-recovery/) |

依赖为 PVE/私网 → admin/DNS/CA/物料 → 节点/Ceph/K8s → CSI/Gateway/数据 → 交付 → 观测 → 安全/恢复。灾难恢复时先从已验证的独立副本恢复 DNS/CA/admin、制品与控制面，再按各数据域的恢复点和幂等边界恢复业务。共用 PVE/SSD 的副本不提供独立故障域。

Ansible 的 [ansible.cfg](../ansible/ansible.cfg)、inventory 和 roles 相对结构不变。制品源的引导与恢复例外仍按[物料源验证](../ansible/playbooks/verify-artifact-sources.yml)处理。日常操作使用 [ops](../ops/README.md)，危险学习与故障操作单列 [drills](../drills/README.md)，历史记录见 [records](../records/README.md)。
