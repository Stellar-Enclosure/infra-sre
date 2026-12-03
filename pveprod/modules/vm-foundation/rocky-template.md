# 03 Rocky Linux 10 模板

[整体部署顺序](../../README.md) · [上一步，私网与管理网络](../host-network/README.md) · [下一步，admin 引导](admin-bootstrap.md)

本步骤将固定版本的 Rocky Linux GenericCloud 镜像导入 PVE，制作后续 15 台 VM 共用的关机模板。PVE 为克隆生成独立 MAC 和 Cloud-Init 数据，客体在首次启动时建立自身身份。模板和基础服务使用本地 SSD，符合架构中集群外恢复入口的依赖安排。[物理拓扑与创建顺序](../../inventory/vms.yaml) · [组件依赖与控制权](../../bootstrap/README.md)

## 前置条件

- PVE 主机已完成版本、CPU、KVM 和存储检查，`vmbr1`、转发与 NAT 配置已核对。客体侧出口在 04 的 admin 首次启动时验证。
- 私网为 `172.22.92.0/24`，PVE 网关为 `172.22.92.1`。核对 [02 的网络与管理入口](../host-network/README.md) 已完成环境隔离和路由检查。
- [宿主机台账](../../inventory/host.yaml)的 `storage.vm_images_id` 已交接为 `local-lvm`。导入前复查实际可用空间可覆盖 488 GiB 系统盘、模板和增长空间。
- PVE 中模板 VMID `9000` 与名称 `rocky10-cloud-template` 空闲。

镜像固定为 `Rocky-10-GenericCloud-Base-10.3-20261112.0.x86_64.qcow2`，SHA-256 为 `68eae06d402c8b19e7dca06e85bdc43a3476089afa3ee20d93d0d43cf9871e9e`。实际安装与验收结果已登记在 [2026-11-24 执行记录](../../records/03-rocky-template/2026-11-24.md)。[Rocky 镜像发布目录](https://download.rockylinux.org/pub/rocky/10/images/x86_64/) · [Rocky Cloud-Init](https://docs.rockylinux.org/guides/virtualization/cloud-init/01_fundamentals/)

## 1. 当前 PVE Shell 参数

**位置为 PVE Node → Shell，root，Bash。** 将 `STORE` 与[宿主机台账](../../inventory/host.yaml)核对，将 `BRIDGE`、`GATEWAY` 与步骤 02 的验收记录核对，再在当前 Shell 定义下列变量。`BOOT_DNS` 按已登记的可用解析器填写，04 用首台 admin 验证其来宾访问路径。

```bash
STORE=local-lvm
BRIDGE=vmbr1
GATEWAY=172.22.92.1
PREFIX=24
TEMPLATE=9000
WORK=/root/cnpl-pve9
install -d -m 0700 "$WORK"
read -r -p '输入可从 VM 私网访问的引导 DNS IPv4: ' BOOT_DNS
```

04、05 步骤继续在该 PVE Shell 使用这些变量。为避免会话断开后重复输入，现场已将上述参数持久化到 `/root/cnpl-pve9/env.sh`（权限 `0600`，`BOOT_DNS=114.114.114.114`），新会话可直接执行 `source /root/cnpl-pve9/env.sh` 恢复。

`GATEWAY`、`PREFIX`、04 的 admin 地址、05 的 VM 清单与步骤 02 的 L2TP/IPsec 路由和 ACL 使用同一份地址规划。

## 2. 下载并校验镜像

**位置为上述 PVE Shell，root。** 下载完成且校验通过后，将临时文件改为正式文件名。网络中断后可以重跑本段。若官方下载端点过慢，可替换为同文件名的国内镜像（如上海交通大学镜像 `https://mirror.sjtu.edu.cn/rocky/10/images/x86_64/$image`），并以同一份 SHA-256 校验。

```bash
(
  set -euo pipefail
  cd "$WORK"
  image=Rocky-10-GenericCloud-Base-10.3-20261112.0.x86_64.qcow2
  sha256=68eae06d402c8b19e7dca06e85bdc43a3476089afa3ee20d93d0d43cf9871e9e
  if [[ ! -f "$image" ]]; then
    curl -fL --retry 3 -o "$image.part" "https://download.rockylinux.org/pub/rocky/10/images/x86_64/$image"
    printf '%s  %s\n' "$sha256" "$image.part" | sha256sum -c -
    mv -- "$image.part" "$image"
  fi
  printf '%s  %s\n' "$sha256" "$image" | sha256sum -c -
  qemu-img info "$image"
)
```

记录 `qemu-img info` 的格式和虚拟大小。最小的 dns 系统盘预算为 24 GiB，确认镜像虚拟大小至多为 24 GiB 后再继续。其他 VM 使用 32 或 48 GiB 系统盘。

## 3. 建立 UEFI 与 Cloud-Init 模板

**位置为上述 PVE Shell，root。** 以 UEFI、Q35、`cpu: host`、VirtIO SCSI 和 VirtIO 网卡创建模板，NoCloud 盘承载每台客体的首次启动配置。`ciupgrade=0` 让首轮安装使用固定镜像，补丁按后续主机基线步骤执行。[Proxmox Cloud-Init 配置](https://github.com/proxmox/pve-docs/blob/master/qm-cloud-init.adoc)

```bash
(
  set -euo pipefail
  image="$WORK/Rocky-10-GenericCloud-Base-10.3-20261112.0.x86_64.qcow2"
  printf '%s  %s\n' 68eae06d402c8b19e7dca06e85bdc43a3476089afa3ee20d93d0d43cf9871e9e "$image" | sha256sum -c -
  pvesh get /cluster/nextid --vmid "$TEMPLATE"
  qm create "$TEMPLATE" --name rocky10-cloud-template --ostype l26 \
    --cores 2 --memory 2048 --cpu host --machine q35 --bios ovmf \
    --scsihw virtio-scsi-single --net0 "virtio,bridge=$BRIDGE" --agent enabled=1
  qm set "$TEMPLATE" --efidisk0 "$STORE:1,efitype=4m,pre-enrolled-keys=0" \
    --scsi0 "$STORE:0,import-from=$image,discard=on" \
    --ide2 "$STORE:cloudinit" --citype nocloud --ciupgrade 0 \
    --ciuser ops --nameserver "$BOOT_DNS" \
    --boot order=scsi0 --serial0 socket
  qm template "$TEMPLATE"
  qm config "$TEMPLATE"
)
```

创建遇到已占用 VMID 时停止。若导入中途失败，保存任务日志，用 `qm config 9000` 核对已有磁盘和执行进度，再补完当前模板。

## 4. 预配置边界说明（模板 vs 克隆时注入）

| 项目 | 模板 `9000` 预配置 | 克隆时（04/05）按台注入 / 首次启动完成 |
| --- | --- | --- |
| **网络** | 网卡模型 `virtio`、网桥 `vmbr1`、引导 DNS `114.114.114.114`；网关 `172.22.92.1` 与掩码 `/24` 固化在 `/root/cnpl-pve9/env.sh`。 | 每台 VM 静态 IPv4 在 `qm clone` 后、`qm start` 前通过 `--ipconfig0 "ip=$ip/$PREFIX,gw=$GATEWAY"` 写入各自 Cloud-Init ISO，首次开机即生效。 |
| **磁盘** | `virtio-scsi-single` 控制器、`discard=on`、UEFI EFI 盘及 `10 GiB` 最小基础盘（保证兼容最小 `24 GiB` 节点）。 | 克隆后按台账执行 `qm disk resize` 扩至 `24G / 32G / 48G`，首次开机由 Cloud-Init 自动扩展根分区。 |
| **Hostname** | 不在模板写死（避免 15 台机器冲突）。 | `qm clone ... --name <hostname>` 时，PVE Cloud-Init 自动将 VM 名称作为客体 hostname。 |
| **用户与密钥** | 预配默认运维用户 `ciuser: ops`。 | `admin` 注入 `mac.pub`，其余 14 台注入 `deploy.pub`；`root` 统一初始口令在客体首次启动验收时设置。 |
| **NTP 与软件** | 保持官方纯净镜像不开机改装，确保每台克隆体拥有独立 `/etc/machine-id` 与 SSH Host Key。 | 04/05 首次启动安装 `qemu-guest-agent`、`chrony`、`firewalld` 并先对默认上游同步；步骤 06 部署内网 NTP 后统一切换。 |

## 验收与交接

- 已记录镜像文件名、SHA-256、格式（`qcow2`）、虚拟大小（`10 GiB`）、实占（`542 MiB`）及实际存放位置，详见 [2026-11-24 执行记录](../../records/03-rocky-template/2026-11-24.md)。
- `qm config 9000` 中 `template: 1`、`bios: ovmf`、`cpu: host`、`scsi0`、Cloud-Init 盘和 `vmbr1` 符合登记。
- 模板处于 `stopped` 关机状态，`local-lvm` 剩余可用约 `756.72 GiB`，磁盘可供完整克隆。
- 已将模板 VMID `9000`、`local-lvm`、`vmbr1`、`172.22.92.1/24` 和 `BOOT_DNS=114.114.114.114` 固化至 `/root/cnpl-pve9/env.sh` 并交接给 04。客体的实际启动、CPU 能力和身份生成在首台 admin 验收。

