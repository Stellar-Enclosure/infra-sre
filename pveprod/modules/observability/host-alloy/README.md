# Stage 12 宿主机 Alloy

[Ansible 入口](../../../ansible/playbooks/stage12-alloy-host.yml) · [角色](../../../ansible/roles/alloy_host) · [制品锁](../artifacts/README.md)

`admin` 执行 Ansible，目标是 `ProdPVE92`、`admin`、`dns`、`harbor`、`gitlab` 和 `nexus`。各主机先用自己的写入身份通过内部 CA、主机名和固定 VIP 验证，再安装相同版本的签名 Alloy。Ingest 使用 `/prometheus/api/v1/write` 和 `/loki/api/v1/push`，凭据从 `admin` 的受控文件经 `no_log` 下发到主机的 `0600` 文件。Alloy 运行时由 systemd 的 `LoadCredential` 读取密码。

| 主机 | 采集 |
| --- | --- |
| ProdPVE92 | OS、PVE 虚拟机状态、local-lvm 数据和元数据比例、SSD SMART 健康和温度、PVE/Nginx/IPsec/Mihomo journal |
| admin | OS、管理进程 journal、Stage 12 Watchdog 本地指标、26 个严格 TLS 证书探针、固定只读 Ceph OSD 容量 textfile |
| dns | OS、BIND/chronyd journal、BIND 请求/响应与缓存统计、Chrony 偏移与同步状态 |
| harbor | OS、Harbor Core/Registry/Trivy/Jobservice 文件日志与本地服务 journal；原生 exporter/Core/Registry/Jobservice 指标 |
| gitlab | OS、Puma、Sidekiq、Workhorse、Gitaly、PostgreSQL、Redis 与 GitLab exporter 原生指标，同组 GitLab 服务日志 |
| nexus | OS、Nexus 原生 JVM 与仓库指标、Nexus/Nginx journal |

每台主机的原生 Alloy HTTP 服务绑定 `127.0.0.1:12345`。日志采用服务白名单，含凭据标识的行在上报前丢弃。Prometheus WAL 与 Loki WAL 共用专属 256 MiB 的 ext4 只用于采集状态及缓冲，挂载时启用 `nodev,nosuid,noexec`。Loki WAL 使用 1.22.0 的实验功能，部署时固定相应启动参数和制品版本。

PVE exporter 的根文件系统从 Harbor 按摘要导入，以只读 `RootDirectory` 和 systemd 动态账号运行。HTTP 绑定 `127.0.0.1:9221`，PVE API 请求在本机按 PVE CA 和证书 SAN 校验。PVE 监控账号及独立 token 均仅关联 `PVEAuditor`。宿主机本身使用现有 ISP DNS。Alloy 通过服务专用的 hosts 文件使用权威内网 DNS 已验证的 `.201` 入口。Nexus 采集使用只有 `nx-metrics-all` 的专用身份。

GitLab 单个原生端点实测最多约 23,540 个样本。采集限额设为 32,000，远端写入前保留运行诊断所需的指标族。逐表统计、GitLab SQL 和请求类别明细留在相应原生端点。GitLab 专用 Alloy `MemoryHigh` 为 320 MiB，`MemoryMax` 为 384 MiB，给七个应用端点与宿主机采集保留同进程内存余量。

## 恢复与复验

将本目录、Ansible 入口、角色、现有 inventory 和 `ansible.cfg` 同步到 `admin:~/.local/state/cnpl/pveprod-12-host-alloy/`，保持仓库中的相对布局。从管理端建立目的地限定的临时 SSH agent，将既有 PVE 管理 key 的可用目标限制为 `ops@admin` 和 `admin` 转发到 `root@ProdPVE92`。将管理端已信任的 PVE host key 放入 `admin` 下同目录的 `pve_known_hosts`，权限 `0600`。PVE 实际连接私网 `.1`，允许用已登记公网 IP 作为 host key 别名。

在 `admin` 执行以下命令。`prepare-nexus-metrics.py` 按用户名、角色和权限校验现有身份，需恢复时从 `admin` 的受控凭据源重建所需信任。

```bash
stage="$HOME/.local/state/cnpl/pveprod-12-host-alloy"
python3 "$stage/modules/observability/host-alloy/prepare-pve-image.py" "$stage/pve-exporter.oci.tar"
python3 "$stage/modules/observability/host-alloy/prepare-nexus-metrics.py"
"$HOME/.venvs/cnpl-ansible/bin/python" "$stage/modules/observability/host-alloy/validate-config.py" "$stage"
cd "$stage/ansible"
marker="cnpl-stage12-host-proof-$(openssl rand -hex 8)"
"$HOME/.venvs/cnpl-ansible/bin/ansible-playbook" playbooks/stage12-alloy-host.yml \
  -e alloy_host_apply=true \
  -e "alloy_host_pve_known_hosts=$stage/pve_known_hosts" \
  -e "alloy_host_pve_oci_archive=$stage/pve-exporter.oci.tar" \
  -e "alloy_host_proof_marker=$marker"
python3 "$stage/modules/observability/host-alloy/verify-ingest.py" "$marker"
```

如需隔离单机采集，先停止并禁用目标的 `alloy.service` 并保留 WAL 镜像及日志采集位置。ProdPVE92 对应的附加单元是 `cnpl-stage12-pve-exporter.service`、`cnpl-stage12-pve-thin.timer` 和 `cnpl-stage12-pve-smart.timer`。恢复时对照制品摘要重跑角色。WAL 专用文件按既有标记、类型、权限与大小核对后复用。

故障域演练可在阻断 Loki 的窗口运行 `logger -t cnpl-stage12-alloy-proof -- "$marker"`，恢复后按同一 marker 查询一次补写。在 Loki 信号未恢复期间，通过 Prometheus 查询同主机的新鲜指标确认远端写入路径相互独立。

## 基础服务补强

Harbor 原生 exporter 2.15.5 使用内网制品 `stage12-observability/harbor-exporter@sha256:8f220ec6a6985d2febbf1b8a3ea4b01fe8f4e2819e8e8dae8f3daef9935d2270`。Harbor proxy 在宿主 `127.0.0.1:9091` 依官方 `?comp=core|registry|jobservice` 分发，exporter 容器仅在内部网络监听 8080。四端点同属 `job=stage12-host-harbor`，用 `harbor_endpoint` 区分，保留原生 `component` 标签。实际推拉沿用既有 curl 镜像摘要并增加同内容验证别名 `metrics-proof-20261126`。Registry 原生 HTTP counter 的 `method` 为小写。 [Harbor 原生指标](https://goharbor.io/docs/main/administration/metrics/)

BIND 的 `statistics-channels` 只监听 `127.0.0.1:8053`，SELinux 只新增此 TCP 端口的 `dns_port_t` 类型。每 30 秒由固定脚本从本机 JSON 统计和 `chronyc -c tracking` 生成 `cnpl_bind_*` 与 `cnpl_chrony_*` textfile，再由现有 Alloy 发送。DNS 与 Harbor 的主机地址访问上述采集端口均被拒绝。 [BIND 统计通道](https://bind9.readthedocs.io/en/v9.18.33/reference.html#statistics-channels-block-definition-and-usage)

证书探针由现有 `admin` Watchdog 的独立线程运行，四并发、五分钟一轮。清单覆盖当前 Gateway HTTPRoute、基础服务的内网入口、六个公开别名和 Kubernetes API VIP。所有握手校验域名及证书链，API VIP 使用安装时提取的 Kubernetes CA。`cnpl_tls_probe_success` 表示验证成功，`cnpl_tls_certificate_remaining_days` 与 `cnpl_tls_certificate_not_after_seconds` 记录叶证书的有效期。六个原有黑盒探针另输出 `cnpl_watchdog_probe_http_status`，超时或 TLS 验证失败通过既有 success 指标上报。 [证书目标](../notification/tls-targets.json)
