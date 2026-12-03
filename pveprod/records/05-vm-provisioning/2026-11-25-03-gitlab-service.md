# 步骤 05–06 · 单元 03：`gitlab`（VMID `913`）GitLab CE 服务与反代预配置 · 2026-11-25

[步骤 05–06 总览](../../modules/vm-foundation/provisioning.md) · [VM 建机记录](2026-11-24-02-gitlab.md) · [内部 CA 记录](2026-11-25-02-internal-ca.md) · [VM 规划台账](../../inventory/vms.yaml) · [GitLab 规范](../../modules/vm-foundation/services.md)

在 `gitlab`（VMID `913`，`172.22.92.13`）完成 `gitlab-ce-19.5.8-ce.0.el10` 部署、内部 TLS 启用、低内存收敛（停用内置 Prometheus / Alertmanager / Container Registry，`puma` 设为 2 worker）、`root` 受控初始口令设置、HTTPS API 与 Git 冒烟验证、重启恢复复验，以及 `ProdPVE92` 侧 `gitlab.egon.top` 反代预配置。

## 部署与收敛配置

- **Role 与 Playbook**：新增 [roles/gitlab_server](../../ansible/roles/gitlab_server/tasks/main.yml)、[playbooks/gitlab.yml](../../ansible/playbooks/gitlab.yml) 及 [inventories/pveprod/host_vars/gitlab.yml](../../ansible/inventories/pveprod/host_vars/gitlab.yml)。
- **仓库与签名校验**：使用南京大学镜像源 `https://mirrors.nju.edu.cn/gitlab-ce/yum/el10/`（HTTPS TLS 校验），预先校验指纹并导入 GitLab 官方 GPG 公钥（`F6403F6544A38863DAA0B6E03F01618A51312F3F`、`98BFDB87FCF10076416C1E0BAD997ACC82DD593D`），开启软件包 GPG 签名检查（`gpgcheck: true`）。
- **证书与实例配置**：
  - 使用内部私有 CA 签发的 `gitlab.svc.internal.egon.top` 证书链与私钥（同时包含 SAN `gitlab.egon.top`、`172.22.92.13`），并将内部根 CA 导入 `/etc/gitlab/trusted-certs/`。
  - 配置 `external_url "https://gitlab.svc.internal.egon.top"`，启用内置 Nginx HTTP/2 与可信反代 `172.22.92.1/32`（`trusted_proxies` / `real_ip`），HTTP 自动重定向 HTTPS，启用 `skip-auto-reconfigure`；停用重复内置组件 `prometheus`、`alertmanager`、`registry`，`puma['worker_processes'] = 4`。
  - 通过 `pveprod/.env` 受控输入设置初始化 `root` 口令（任务启用 `no_log`，随后删除默认临时口令文件）。
- **防火墙与反代调优**：
  - `gitlab` 保持 `cnpl-ssh-mgmt`（TCP 22），面向私网 `172.22.92.0/24` 放行 `80/tcp`、`443/tcp`、`22/tcp`。
  - 仓库更新 [gitlab-https.conf](../../modules/host-network/nginx/gitlab-https.conf) 与全局调优片段 [cnpl-perf.conf](../../modules/host-network/nginx/cnpl-perf.conf) 并同步至 `ProdPVE92`（`/etc/nginx/sites-available/gitlab-https`、`conf.d/cnpl-perf.conf`）：启用 `http2 on;`、上游 `keepalive 32` TLS 连接复用、响应缓冲、`ssl_session_cache shared:CNPL_SSL:20m` 与 `gzip_proxied any`。随后将 受控证书目录 `pveprod/tls/gitlab`（原证书不入库） 公网证书（`CN=gitlab.egon.top`、SAN 含 `www.gitlab.egon.top`）安装至 `ProdPVE92` `/etc/nginx/tls/gitlab.egon.top/{fullchain.pem,privkey.pem}`，软链启用 `/etc/nginx/sites-enabled/gitlab-https` 并重载 Nginx；`223.5.5.5` 解析 `gitlab.egon.top -> 125.94.244.47`，PVE 本机测试 HTTP/2 复用 `/-/manifest.json` `0.029s`、`/users/sign_in` `0.047s`（`200`），公网访问日志实测已正常返回登录页静态资源（`200`）。

## 验证与重启复验

- **组件与内存基线**：`sudo gitlab-ctl status` 全部 13 个必需进程（`gitaly`、`gitlab-exporter`、`gitlab-kas`、`gitlab-workhorse`、`logrotate`、`nginx`、`node-exporter`、`postgres-exporter`、`postgresql`、`puma`、`redis`、`redis-exporter`、`sidekiq`）均为 `run`；已排除 `prometheus`、`alertmanager`、`registry`。调整为 4 个 Puma worker 后整机内存占用约 `4111 MiB / 15663 MiB`（`available 11552 MiB`，`Swap: 0`）。
- **健康自检**：`gitlab-rake gitlab:check SANITIZE=true` 全项通过。
- **HTTPS 与 Git 冒烟验证**：
  - `https://gitlab.svc.internal.egon.top/users/sign_in` 返回 `200`；HTTP 请求返回 `301`；未认证 `/api/v4/user` 返回 `401`；`ProdPVE92` 经内部 CA 访问 `https://172.22.92.13:443/users/sign_in` 返回 `200`。
  - 使用系统 CA 信任链通过 GitLab API 创建临时 PAT 与测试项目、完成 HTTPS `git clone` 与 `git push` 冒烟验证；测试结束后已彻底清除临时项目与 PAT（`gitlab-rails runner` 复核 `[Project.count, PersonalAccessToken.active.count]` 为 `[0, 0]`）。
- **PVE 重启复验**：执行 `qm reboot 913` 后 Guest Agent、所有 GitLab 服务与 HTTPS 登录页（`200`）自动恢复；复跑 `ansible-playbook playbooks/verify.yml --limit admin,dns,gitlab`（`admin: ok=25`、`dns: ok=23`、`gitlab: ok=23`，均 `changed=0`）及 `ansible-playbook playbooks/gitlab.yml`（`ok=29 changed=0`）零变更通过。
