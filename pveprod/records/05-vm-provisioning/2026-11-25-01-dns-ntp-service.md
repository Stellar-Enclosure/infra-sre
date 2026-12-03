# 步骤 05–06 · 单元 01：`dns`（VMID `911`）BIND9 与内部 NTP 服务交付 · 2026-11-25

[步骤 05–06 总览](../../modules/vm-foundation/provisioning.md) · [VM 建机记录](2026-11-24-01-dns.md) · [VM 规划台账](../../inventory/vms.yaml) · [DNS/NTP 规范](../../modules/vm-foundation/services.md)

在 `dns`（VMID `911`，`172.22.92.11`）完成 BIND9 内部权威/转发解析（`internal.egon.top` 与反向区 `92.22.172.in-addr.arpa`）以及内部 NTP 服务端启用，并将 `admin`、`gitlab` 的 DNS 与 NTP 客户端切换至 `172.22.92.11`。

## 变更清单

- **DNS 服务端**：新增 [roles/dns_server](../../ansible/roles/dns_server/tasks/main.yml) 与 [playbooks/dns.yml](../../ansible/playbooks/dns.yml)，托管 `/etc/named.conf`、正向区 `internal.egon.top`（含 `mgmt` / `svc` / `k8s` 全部已规划 A 记录）与反向区 `92.22.172.in-addr.arpa` PTR 记录；`dns` 主机自身保留外部引导解析 `114.114.114.114` 作为独立上游，避免解析自循环。
- **NTP 服务端与客户端切流**：更新 [inventories/pveprod/host_vars/dns.yml](../../ansible/inventories/pveprod/host_vars/dns.yml)（启用 `ntp_server_serve_clients: true`、`allow 172.22.92.0/24`）及 [inventories/pveprod/group_vars/all.yml](../../ansible/inventories/pveprod/group_vars/all.yml)（`dns_client_servers: [172.22.92.11]`、`ntp_client_sources: [172.22.92.11]`）。
- **网络刷新竞态修复**：修正 [roles/dns_client/tasks/main.yml](../../ansible/roles/dns_client/tasks/main.yml) 中 `nmcli connection up` 执行方式，改为同步收敛 `/etc/resolv.conf`，消除重启/重配时竞态。
- **防火墙放行**：`dns` 在保留 `cnpl-ssh-mgmt`（TCP 22）的同时，仅面向私网 `172.22.92.0/24` 放行 `53/tcp`、`53/udp` 与 `123/udp`。

## 验证与重启复验

- **Playbook 部署与幂等**：从 `admin` 执行 `ansible-playbook playbooks/dns.yml`，完成部署后再次重跑确认 `changed=0`。
- **PVE 重启复验**：执行 `qm reboot 911` 后验证 `named` 与 `chronyd` 均处于 `active (running)` 并正常监听端口。
- **正反向解析与外部转发**：
  - `dig @172.22.92.11 gitlab.svc.internal.egon.top +short` → `172.22.92.13`
  - `dig @172.22.92.11 -x 172.22.92.13 +short` → `gitlab.svc.internal.egon.top.`
  - `dig @172.22.92.11 egon.top +short` → `125.94.244.47`
- **全量只读验收**：`ansible-playbook playbooks/verify.yml --limit admin,dns,gitlab` 全部通过（`changed=0`），确认 `admin` 与 `gitlab` 的 `/etc/resolv.conf` 仅保留 `172.22.92.11` 且 `chronyc` 选定内部同步源 `172.22.92.11`。
