# 04 admin 引导与 Ansible 基础初始化

[整体部署顺序](../../README.md) · [上一步，Rocky 模板](rocky-template.md) · [下一步，其余 VM](provisioning.md)

本步骤从模板创建首台 admin，建立 Ansible 控制端，并从这台机器开始执行所有 Rocky VM 共用的 `base` 初始化。05 继续复用同一套 role；DNS、NTP、软件供应等能力逐项就绪后追加相应客户端配置，07–08 再组合 Kubernetes 与 Ceph 的专用 role。管理执行器与恢复材料位于集群外。[架构层次与自举依赖](../../README.md) · [主机、身份与秘密管理](../security-dr/README.md)

**交付状态：** 已于 2026-11-24 完成 `pveprod/ansible/`（`bootstrap-admin`、`base`/`admin_tools`/`dns_client`/`ntp_client`/`host_firewall`/`os_updates` 及 `admin.yml`/`base.yml`/`verify.yml`/`updates.yml`）交付，并完成首台 `admin`（VMID `915`）建机、控制端自举、初始化、控制台 `root` 登录、幂等性与重启复验，详见 [2026-11-24 执行记录](../../records/04-admin-bootstrap/2026-11-24.md)。其余 14 台 VM 的创建与基础服务合并推进见 [05–06 合并实施](provisioning.md)。

## 初始化分层与控制权

采用可组合的 role，不按阶段复制 `base-v1`、`infra-v2`、`k8s-v3` 三套配置。`base` 本身随 Git 提交演进，admin、基础服务 VM 和集群节点共用同一个实现。每台机器在基础初始化后，按主机组追加能力。

| 层次 / role | 负责内容 | 应用对象与时机 |
| --- | --- | --- |
| `base` | 公共包、管理用户与 sudo 策略、SSH 通用策略、SELinux Enforcing、Guest Agent、时区和日志容量 | 04 的 admin；05 的全部新 VM；以后按需重跑 |
| `admin_tools` | 校验 Ansible 控制端运行环境、模块加载、执行目录、inventory 与台账一致性（不触发安装或升级） | admin，07-04 补齐 Helm/kubectl 自检与显式升级入口，实施要求见 [07-04 工具准备](../kubernetes/README.md#helm-工具物料与升级) |
| `dns_client`、`ntp_client` | 按显式配置使用引导或内部 DNS/NTP | 普通客体；对应服务验证后切换配置 |
| `host_firewall` | 合并公共管理规则与已启用角色的端口声明，维护客体防火墙 | 所有受管客体；保留已启用服务的规则 |
| `os_updates` | 按版本计划更新软件、判断重启需要并安排维护 | 新机基线建立或独立维护批次；不隐含在每次 `base` 重跑中 |
| 基础服务、Kubernetes、Ceph role 组 | 提供服务或管理特定工作负载，详见 [05–06 的角色组合](provisioning.md#4-按能力组合角色) | 仅对匹配主机组执行 |

`base` 公共包清单以 Rocky 10 实际仓库为准，至少覆盖 `openssh-server`、`openssh-clients`、`sudo`、`python3`、`qemu-guest-agent`、`chrony`、`firewalld`、`ca-certificates`、`curl`、`tar`、`rsync` 及日志工具；记录实际版本和签名。DNF 模块需要的 Python 绑定随受管端依赖一起核验。公共工具增减维护同一清单，不要求重新制作所有 VM。

为防止后续重跑覆盖配置，遵守以下边界：

- PVE/qm 管 VM 与虚拟硬件，Cloud-Init 建立首次启动的主机名、地址和 SSH 授权；`base` 核对这些身份，不重置 machine-id、主机密钥或 Cloud-Init 状态。
- `base` 安装基础服务并保持必要服务运行，不改写活动 DNS、`/etc/chrony.conf` 时间源、DNF 仓库和代理配置。普通主机的时间配置归 `ntp_client`；NTP 服务端归 `ntp_server`，同一主机不由两者同时写 chrony 配置。
- `host_firewall` 使用当前启用角色的完整规则集合，`base` 重跑不清空角色端口。SSH、sudo 或防火墙变化前保留第二条管理连接与可恢复配置，变更后复验登录。
- K8s 的 swap、内核参数、containerd，以及 Ceph 的运行时、OSD 设备操作不属于通用 `base`；数据盘只由有明确设备清单的专用流程处理。
- 初始 root 口令仍沿用[受控输入约定](../../README.md#初始管理员口令)。自动化仅接收受控秘密引用或哈希，敏感任务使用 `no_log` 并关闭敏感 diff；不复制管理 Mac 的 `.env` 到仓库或模板，日常重跑不隐式轮换口令。

03 的 `9000` 继续作为原始云镜像模板，04–05 的标准化不依赖先制作成品模板。以后若为加速建机预装公共包，也必须从专用制作机执行同一个 `base`，封装验收后发布；模板不替代现有机器的配置维护。[Ansible roles](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_reuse_roles.html)

## 前置条件

- 03 的关机模板 `9000` 已登记，目标存储和 PVE 侧私网配置已核对。
- admin 使用 VMID `915`、`172.22.92.15/24`、2 vCPU、4 GiB 内存及 32 GiB 系统盘，名称和地址空闲。
- Mac 用于登录 admin 的 SSH 公钥已放到 PVE 的 `/root/cnpl-pve9/mac.pub`。
- 已准备不依赖本轮 GitLab、Nexus、Harbor 的引导物料：配置仓库工作副本、`requirements.txt` / `requirements.yml`、受信任 PyPI/Galaxy 来源与 TLS 校验路径。引导 DNS、时间源和直连出口分别有可用路径。

## 1. 恢复参数并定义克隆函数

**位置为 PVE Node → Shell，root，Bash。** 继续使用 03 的 Shell。新会话先核对并执行 `source /root/cnpl-pve9/env.sh` 恢复已登记参数；文件不存在时按 [03 的当前 PVE Shell 参数块](rocky-template.md#1-当前-pve-shell-参数)恢复，再运行下面的函数定义。

函数先检查公钥和 VMID，完整克隆后再设置 CPU、固定内存、ops 用户、公钥与静态网络。配置或扩盘失败时停止当前调用，已创建 VM 的状态供人工核对。

```bash
clone_rocky() (
  set -euo pipefail
  local id=$1 name=$2 cores=$3 ram_gib=$4 disk_gib=$5 ip=$6 pubkey=$7
  : "${STORE:?请先登记目标存储}"
  : "${TEMPLATE:?请先登记模板 VMID}"
  : "${GATEWAY:?请先登记私网网关}"
  : "${PREFIX:?请先登记私网前缀长度}"
  : "${BOOT_DNS:?请先登记可用的引导 DNS}"
  ssh-keygen -l -f "$pubkey" >/dev/null
  pvesh get /cluster/nextid --vmid "$id" >/dev/null
  qm clone "$TEMPLATE" "$id" --full 1 --storage "$STORE" --name "$name"
  qm set "$id" --cores "$cores" --memory "$((ram_gib * 1024))" --balloon 0 \
    --ciuser ops --sshkeys "$pubkey" --nameserver "$BOOT_DNS" \
    --ipconfig0 "ip=$ip/$PREFIX,gw=$GATEWAY"
  qm disk resize "$id" scsi0 "${disk_gib}G"
  qm cloudinit update "$id"
)
```

## 2. 创建并启动 admin

**位置为上述 PVE Shell，root。** 首次创建时运行本段。VMID 已占用时先查看 PVE 任务与 `qm config 915`，按实际进度完成当前 VM。

```bash
(
  set -euo pipefail
  clone_rocky 915 admin 2 4 32 172.22.92.15 "$WORK/mac.pub"
  qm start 915
)
```

**位置为 Mac。** 连入[步骤 02 的 L2TP/IPsec](../host-network/README.md#3-macos-l2tpipsec)，用 `route -n get 172.22.92.15` 确认走 PPP 接口，再执行 `ssh ops@172.22.92.15`。首次连接前，在 PVE Console 或 `qm terminal 915` 查看 Cloud-Init 输出的主机指纹，与客户端提示核对。[Cloud-Init 控制台指纹](https://docs.cloud-init.io/en/latest/reference/yaml_examples/ssh.html#control-ssh-key-printing-to-console)

## 3. 验证首次启动与最小自举条件

**位置为 admin，ops。** 等待 Cloud-Init 完成，核对主机名、网络、解析、系统盘、Python 和提权。Cloud-Init 未完成或报错时先处理本轮失败，不与它并发修改网络或运行 DNF。

```bash
sudo cloud-init status --wait
hostnamectl --static
/lib64/ld-linux-x86-64.so.2 --help | grep 'x86-64-v3 (supported, searched)'
ip -br -4 address
ip -4 route show default
getent ahostsv4 download.rockylinux.org
command -v python3
sudo -n true
getenforce
lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS
df -hT /
```

这里核对 sudo 当前是否能非交互提权；若需口令，首次自举使用交互输入，再按约定管理 sudo，不能将口令写入命令行。Python 缺失时通过已核验的 SSH/控制台和发行版源补齐。首次引导只准备运行自动化需要的最少工具，公共软件与配置交给下一节的 role。

## 4. 建立 Ansible 控制端并初始化 admin

**位置为 admin，ops。** 控制端不锁定 `ansible-core` 与 `ansible.posix` 的具体补丁版本：`requirements.txt` 与 `requirements.yml` 只声明组件名称。`bootstrap-admin` 首次运行时从已配置的受信任软件源安装当前 Python 支持的最新稳定版 `ansible-core`，并结合 `requires_ansible` 元数据与真实模块加载（`ansible.posix.selinux`、`ansible.posix.firewalld`）选择兼容的最新稳定版 `ansible.posix`（若最高版本不兼容则回选较新的兼容版本并报告原因）；`admin_tools`、`admin.yml`、`base.yml` 与 `verify.yml` 均只做只读检查，绝不隐式安装或升级控制端。不得为了取得工具先要求本轮 Nexus、GitLab 或 Kubernetes 已存在。

在 `pveprod/ansible/` 统一组织 `roles/`、`playbooks/`、PVE 专用 inventory、`group_vars/`、`host_vars/` 与 collections 清单，具体入口职责如下：

| 入口 | 职责 |
| --- | --- |
| [`bootstrap-admin`](../../ansible/bootstrap-admin) | 首次安装最小控制端、健康时只读自检、通过 `--upgrade` 显式候选取样校验并切换升级 |
| [`playbooks/admin.yml`](../../ansible/playbooks/admin.yml) | 本地执行 `base`、`admin_tools`、当前显式配置的 DNS/NTP 客户端和 `host_firewall`；仅首次自举使用引导配置 |
| [`playbooks/base.yml`](../../ansible/playbooks/base.yml) | 对指定客体执行同一基础初始化，按已登记的当前配置应用 DNS/NTP 等能力；NTP 提供端由自己的 role 管理时间配置 |
| [`playbooks/verify.yml`](../../ansible/playbooks/verify.yml) | 核验配置、服务、身份、重启结果及角色组合，不修改配置 |
| [`playbooks/updates.yml`](../../ansible/playbooks/updates.yml) | 独立选择补丁对象、版本和重启批次 |

admin 也属于受管主机，inventory 使用同一个 `admin` 名称并声明本地连接，解释器绑定运行 Ansible 的 Python；不要再用 `localhost` 登记成第二台主机。其余 VM 使用 `ops`、部署密钥和各自的 Python 路径，经 SSH 管理。主机规格与地址来自 [VM 台账](../../inventory/vms.yaml)，执行清单必须与其核对，避免另维护一份地址真值。[Ansible 控制端与受管端要求](https://docs.ansible.com/projects/ansible/latest/installation_guide/intro_installation.html)

控制端日常运维命令（位于 `admin` 的 `/home/ops/cnpl-pveprod/ansible`）：

```bash
# 1. 首次安装（已健康时重复运行只做只读自检，不安装或升级）
./bootstrap-admin

# 2. 显式升级（重新查询软件源，先验证隔离候选 venv 与 collections，再安全切换）
./bootstrap-admin --upgrade

# 3. 查看实际版本与运行环境
/home/ops/.venvs/cnpl-ansible/bin/ansible --version
/home/ops/.venvs/cnpl-ansible/bin/ansible-galaxy collection list
/home/ops/.venvs/cnpl-ansible/bin/python -m pip freeze

# 4. 升级后只读复验
/home/ops/.venvs/cnpl-ansible/bin/ansible-playbook playbooks/verify.yml --limit admin
```

> **失败恢复：** `--upgrade` 全程先在隔离临时目录完成下载、`pip check`、`requires_ansible` 与模块加载、台账及四个 playbook 语法检查；任何一步失败都不会改动现网 `/home/ops/.venvs/cnpl-ansible` 与 `collections/`。切换阶段若复验异常，脚本会自动从带时间戳的 `.bak.*` 备份目录回滚，也可手动将对应的 `.bak.*` 目录改回原路径恢复执行。

执行顺序：

1. 检查配置语法、所选主机列表与运行环境，确认首轮目标只有 admin；核验实际 DNS、NTP 上游及 DNF 来源。配置仓库先使用本地副本，GitLab 就绪后再接入。
2. 完成已登记版本的初装更新（如需要），执行 `base`、`admin_tools`、引导客户端配置与防火墙合并。时间同步必须验证实际选中上游，不能只看 chronyd 进程运行。
3. 按受控输入设置并验证 root 初始控制台口令，Mac 保持 `ops` 公钥 SSH 登录。自动化记录凭据引用，不输出秘密或密码哈希。
4. 重跑相同配置，确认无非预期变更。用 `ansible --version`、collections 清单、本地模块执行和提权检查证明控制端可用；版本号由本轮实际输出记录。
5. 在 PVE Shell 执行 `qm agent 915 ping`；正常重启 admin 后，从 Mac 重新登录，复核 Cloud-Init、网络、Guest Agent、时间、DNS、DNF 和 Ansible。admin 重启由独立管理入口发起，不能依赖其自身进程继续编排。

初始配置使用已验证的引导 DNS/NTP 和现有 NAT 出口。后续内部服务通过验证后，由客户端 role 更新 admin 的配置，`base` 无需另建一个“infra 版本”。

Nexus 和 Harbor 尚未交付时，首次运行 `admin.yml` 传入 `-e repo_client_enabled=false -e registry_client_enabled=false`。首次安装控制端可直接执行 `./bootstrap-admin`。接入 05–06 私服后，`./bootstrap-admin --upgrade` 使用受管 Nexus；私服故障且确需重建控制端时，通过 `CNPL_BOOTSTRAP_ALLOW_PUBLIC=1 ./bootstrap-admin --upgrade` 显式使用引导源。 [05–06 制品源交接](provisioning.md#制品源交接)

## 5. 准备 admin 到受管 VM 的部署密钥

**位置为 admin，ops。** 首次准备时运行 `ssh-keygen -t ed25519 -a 64 -f ~/.ssh/cnpl_pve9_deploy`。已有该密钥时核对后继续使用。将生成的 `~/.ssh/cnpl_pve9_deploy.pub` 内容放到 PVE 的 `/root/cnpl-pve9/deploy.pub`，私钥由 admin 的 ops 持有。

**位置为 PVE Shell，root。** 执行 `ssh-keygen -lf /root/cnpl-pve9/deploy.pub`，与 admin 上该公钥的指纹比对。05 的其他 VM 使用这把公钥，后续管理通过 Mac → admin → 受管 VM 的路径进行。

admin 保持 SSH 主机密钥检查启用；受管机的可信指纹先从 PVE Console 核对后写入受控 `known_hosts`。Guest Agent 在 `base` 安装启动后才参与交叉核验，不作为第一次建立 SSH 信任的前置条件。部署私钥只留在 admin 的受限目录及受控恢复副本中。

## 验收与交接

- admin 的主机名为 `admin`，IP、路由、4 GiB 固定内存和系统盘与清单一致。
- `root` 已设置默认初始口令并通过 PVE Console 登录。
- Cloud-Init 为 `done`，DNS 与 Rocky 软件源可用，SELinux 为 `Enforcing`，firewalld 和 chronyd 活动，Guest Agent 响应。
- 已交付可执行的 bootstrap（支持首次安装、健康自检与 `--upgrade` 候选校验升级）、Ansible roles/playbooks；admin 在统一 inventory 中，`base` 和引导客户端配置已实际执行，控制端模块加载与提权检查通过。
- 已记录配置提交、公共包实际版本、DNS/NTP 上游、执行输出和幂等结果；此时内部 DNS/NTP/仓库等能力仍按实际状态登记，不能预填为可用。
- admin 正常重启后能重新登录，网络和基础软件保持有效。
- 已记录 admin 的 MAC、UUID、machine-id 与 SSH 主机指纹，供下一步比对唯一性。
- `/root/cnpl-pve9/deploy.pub` 已核对，可以为其他 VM 注入公钥。下一步使用函数定义和参数块，继续批量创建剩余 14 台。

