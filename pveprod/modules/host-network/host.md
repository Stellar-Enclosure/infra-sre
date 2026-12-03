# 01 PVE 宿主机与资源核验

[返回部署总览](../../README.md) · [宿主机台账](../../inventory/host.yaml) · [2026-11-24 执行记录](../../records/01-pve-host/2026-11-24.md) · [下一步：VM 私网和管理入口](README.md)

`ProdPVE92` 已完成宿主机核验、口令同步和 PVE 软件包更新，运行内核为 `7.0.14-30-pve`。PVE 数据中心下的在线节点和数据中心备注均为 `ProdPVE92`。管理 Mac 可用 `ssh ProdPVE92` 公钥登录。

## 本步工作

完成 PVE 9.2 ISO 安装和首轮核验，确认实际管理入口、KVM 能力与 VM 存储能承载首批规模。供应商交付单、远程控制台和实际 PVE 输出作为本机台账。[物理拓扑](../../inventory/vms.yaml) · [资源容量](../../SELECTIONS.md#实施和容量交接)

| 项目 | 本机信息与核验依据 |
| --- | --- |
| CPU | 2 × Intel Xeon Platinum 8259CL，实测每插槽 24 核、每核 2 线程，共 48 物理核和 96 逻辑 CPU。 |
| 内存 | 128 GB DDR4，首批 VM 固定分配 92 GiB；核对宿主机可用内存及 PVE 启动、维护余量。 |
| 硬盘 | 单块 960 GB SSD，约 894 GiB 原始容量；首批系统盘合计 488 GiB，另有模板、EFI、Cloud-Init 与增长开销。 |
| 网络 | `nic0` 实测以 1 Gbps 全双工连接 `vmbr0`。带宽 50 Mbps、下行 300 Mbps 和 100G 防御为供应商标称。 |

## 安装与核验

1. ISO 安装器使用供应商交付的管理 IP、掩码、网关和 DNS。新装单 SSD 可采用默认 `ext4 + LVM-thin`。在 **Datacenter → Storage** 记录实际存储 ID，核对 VM 存储支持 `Disk image`。常见配置是 `local` 保存宿主机文件，`local-lvm` 保存 VM 磁盘。
2. 从可信管理网络打开 `https://管理地址:8006`，以 `root@pam` 登录并核验节点 Shell。登记供应商提供的独立恢复入口，引导期间按来源放行所需的 8006 和 22。步骤 02 验收后将常态管理接入切到 L2TP/IPsec。根据实际订阅在 **Node → Updates → Repositories** 选择 Proxmox 软件源，更新后复核版本。
3. 在 **Node → Shell** 用下列命令核对 KVM、容量和上联。在 **Node → Disks** 查看 SSD 的 S.M.A.R.T. 状态。Rocky 10 x86_64 客体需要暴露 `x86-64-v3`，后续模板使用 `cpu: host`。[PVE 9.2 发布说明](https://www.proxmox.com/en/about/company-details/press-releases/proxmox-virtual-environment-9-2) · [Rocky Linux 10 CPU 基线](https://docs.rockylinux.org/releases/)

```bash
pveversion
lscpu
test -c /dev/kvm && echo 'KVM device present'
/lib64/ld-linux-x86-64.so.2 --help | grep 'x86-64-v3 (supported, searched)'
free -h
lsblk -o NAME,MODEL,SIZE,TYPE,FSTYPE,MOUNTPOINTS
pvesm status --content images
df -h /var/lib/vz
ip -br address
ip route show default
```

`pvesm status` 的目标盘可用空间建议达到约 600 GiB，覆盖首批 488 GiB 的逻辑系统盘、模板与增长余量。使用 LVM-thin 时持续跟踪数据和元数据占用，可用 `lvs -o vg_name,lv_name,lv_size,data_percent,metadata_percent` 检查。实际余量不足时先调整 VM 规格或存储布局，再进入批量克隆。业务数据盘和独立备份另行核算。

## 完成与交接

- 记录 PVE 版本、CPU/内存实测、实际存储 ID 及容量、SSD 健康情况、主机上联和管理回退入口。若 KVM 或 x86-64-v3 检查失败，先在宿主机排查。
- 本机无 IPMI。PVE Web 节点 Shell 已验证为 SSH 的备用入口，两者共用公网管理上联。步骤 02 变更管理网络前须确认独立恢复方式。
- 宿主机运行参数以[台账](../../inventory/host.yaml)为准。`vmbr0`、默认路由和现有管理入口交给[步骤 02](README.md)，`local-lvm` 和 `local` 交给[步骤 03](../vm-foundation/rocky-template.md)。客体 CPU、安装和重启由首台 admin 验证。
