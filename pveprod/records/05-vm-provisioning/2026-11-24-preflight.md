# 步骤 05 预检记录 · 2026-11-24

[步骤 05](../../modules/vm-foundation/provisioning.md) · [VM 规划台账](../../inventory/vms.yaml) · [步骤 04 执行记录](../04-admin-bootstrap/2026-11-24.md)

在 `ProdPVE92` 与 `admin` 控制端完成步骤 05 批量建机前的容量、网络、模板、VMID 空闲与自动化控制端预检；随后按逐台分批原则，先创建并初始化 `dns`（VMID `911`）。

## PVE 宿主机与存储预检

| 检查项 | 实测结果 |
| --- | --- |
| 环境参数 `/root/cnpl-pve9/env.sh` | `STORE=local-lvm`、`BRIDGE=vmbr1`、`GATEWAY=172.22.92.1`、`PREFIX=24`、`TEMPLATE=9000`、`WORK=/root/cnpl-pve9`、`BOOT_DNS=114.114.114.114` |
| 部署公钥 `/root/cnpl-pve9/deploy.pub` | 存在（`0644`），指纹 `256 SHA256:pEC4Pf7YxAYp/Jvtohj5tOXR9gsjpAeY/x9QDxVJg8w ops@admin-cnpl-pve9-deploy (ED25519)` |
| 模板 `9000` 状态 | `rocky10-cloud-template` 处于 `stopped`，`bios: ovmf`、`cpu: host`、`machine: q35`、`scsihw: virtio-scsi-single`、`net0: virtio=BC:24:11:6A:D1:11,bridge=vmbr1` |
| 已有虚机 | 仅 `915 admin`（`running`，`4096 MiB`，`32.00 GiB`） |
| 宿主机内存 | `125 GiB` 总量，`8.3 GiB` 已用，`117 GiB` 可用（`8.0 GiB` swap 未用） |
| `local-lvm` (`pve/data`) | 总量 `794,595,328 KiB`，已用 `3,019,462 KiB`（`0.38%`），可用 `791,575,865 KiB`（约 `754.91 GiB`；`Data% 0.38`、`Meta% 0.26`） |
| `local` | 总量 `98,497,780 KiB`，已用 `5,825,600 KiB`（`5.91%`），可用 `87,622,632 KiB` |

## 私网与待建清单预检

- `vmbr1` 为 `UP`（`172.22.92.1/24`），`cnpl-pve-network.service` 为 `active`；`ip neigh show dev vmbr1` 仅见 `admin`（`172.22.92.15`，`bc:24:11:02:a5:06`），`172.22.92.11` 无响应空闲。
- 已在 `ProdPVE92` 生成 `/root/cnpl-pve9/remaining-vms.txt`（共 14 行：`911–914` 与 `1001–1010`），经 `pvesh get /cluster/nextid --vmid <id>` 逐一确认全部 14 个 VMID 均空闲可用。

## `admin` 控制端预检

- 部署私钥 `/home/ops/.ssh/cnpl_pve9_deploy`（`0600`）与公钥（指纹同上）就绪。
- `check-inventory.py` 校验 `inventories/pveprod/hosts.yml` 全部 15 台主机名、VMID 与 IPv4 与 [VM 规划台账](../../inventory/vms.yaml) 一致。
- `ansible [core 2.21.5]` 可用，`ansible-playbook playbooks/verify.yml --limit admin` 返回 `ok=18 changed=0 failed=0`。
- 按逐台分批模式先进入首台 `dns`（VMID `911`）创建与 `base` 初始化，其余 13 台暂不克隆。
