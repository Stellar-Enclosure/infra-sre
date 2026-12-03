# 第 10 阶段本地连接与面板访问手册

浏览器从管理 VPN 或 `admin` 访问数据面板。内网 DNS 为 `172.22.92.11`，三个域名均指向 Cilium Gateway `172.22.92.201`。浏览器需要信任第 06 步内部根 CA。仓库中的公开根证书为 [cnpl-lab-root-ca.crt](../../ansible/files/pki/cnpl-lab-root-ca.crt)，SHA-256 指纹为 `C0:99:72:60:F2:73:1D:09:17:93:41:C6:3E:3E:86:BF:87:5D:98:81:AE:3F:2A:A1:CF:7E:54:F6:2F:CB:78:43`。

Gateway、代理、RedisInsight 和网络策略均从 GitLab 回读的 [platform-data 锁定提交 `7a41b99`](https://gitlab.svc.internal.egon.top/root/platform-data/-/commit/7a41b99086a857c14a50415f3e3871c3a5282281) 应用。三个入口共用 `cnpl-0801/cnpl-phase10-data-panels-tls`。接入工作负载使用 `platform-access/internal-root-ca` 验证内部服务。

RedisInsight 入口按 [锁定提交 `134e58e`](https://gitlab.svc.internal.egon.top/root/platform-data/-/commit/134e58ede4cbf1acbfe47eb6774f41c344ce02a0) 移除了额外的 Basic Auth，旧入口凭据已退役。从管理 VPN 或 `admin` 直接打开，连接 Redis 时由面板使用专用 ACL。

| 地址 | 登录 | 连接参数和 Secret |
| --- | --- | --- |
| [RabbitMQ Test](https://rabbit-test.k8s.internal.egon.top/) | `platform_topology_test` | `data-test/rabbitmq-test-default-user` 的 `username`、`password`，vhost `app-test` |
| [RabbitMQ Prod](https://rabbit-prod.k8s.internal.egon.top/) | `platform_topology_prod` | `data-prod/rabbitmq-prod-default-user` 的 `username`、`password`，vhost `app-prod` |
| [RedisInsight](https://redis.k8s.internal.egon.top/) | 管理 VPN 或 `admin` 直接打开 | 选择 `TEST - redis-test` 或 `PROD - redis-prod`，由面板使用下述 Redis ACL |

RabbitMQ 两个面板均使用根路径。代理用根 CA 和各自 Service 全名校验后端 `15671/TCP` 的 HTTPS。应用 AMQPS 身份继续使用各 vhost 下的 `<cluster>-publisher`、`<cluster>-consumer`、`<cluster>-replay`。

RedisInsight 的预设连接使用 Cluster、TLS、`6379/TCP`，种子分别为 `redis-test-leader.data-test.svc.cluster.local` 和 `redis-prod-leader.data-prod.svc.cluster.local`。两个后端均用专用 `redis-insight` ACL 身份，来源 Secret 为各环境的 `<cluster>-insight-auth`，Pod 使用 `platform-access/redis-insight-connections`。Redis ACL 限制键读写范围为 `cache:*`、`session:*`，并拒绝拓扑和服务端配置管理。配置 PVC 和 `platform-access/redis-insight-encryption-key` 应一起恢复。

Mac 连接 `ProdPVE92 L2TP` 后可用 `dig @172.22.92.11 rabbit-test.k8s.internal.egon.top A` 检查内网解析。当前 Mac 的 `/etc/hosts` 已将三个面板域名固定到 `172.22.92.201`。其他 Mac 可用下列 scoped resolver 通过内网 DNS 解析 Kubernetes 域。浏览器首次连接前把上述第 06 步根证书加入信任链。

```bash
sudo install -d /etc/resolver
printf 'nameserver 172.22.92.11\n' | sudo tee /etc/resolver/k8s.internal.egon.top >/dev/null
```

## PostgreSQL 隧道

先连接 macOS 的 `ProdPVE92 L2TP`，再从仓库根目录运行。脚本将 SSH 绑定到该 VPN 接口，直连内网 `admin`（`172.22.92.15`）。脚本在 Mac 和 `admin` 两端都监听 `127.0.0.1`。每条客户端连接使用独立的 Kubernetes 端口转发。RW 隧道按 CNPG Service 选择当前主库 Pod，RO 隧道通过集群内的 TCP 转发器连接对应的 `-ro` ClusterIP Service，由 Cilium 为每条新建数据库连接选择 Ready 备库。已建立的连接保持原后端，客户端需重连并重试中断的事务。

RO 转发器的声明在 `platform-data/operations/data-access/pg-ro-tunnel`，当前从本地锁定提交 `7c1992634ea670b24fd4fa8d994fd265853651a3` 应用。转发器在测试和生产命名空间分别部署，仅监听 Pod 回环地址。网络策略仅允许访问集群 DNS 和对应实例的备库。数据库证书校验仍由客户端完成。

```bash
pveprod/10-storage-and-data/pg-tunnel up
pveprod/10-storage-and-data/pg-tunnel status
pveprod/10-storage-and-data/pg-tunnel down
```

`up` 自动导出公开根 CA 到 `~/.local/share/cnpl/pveprod-10/internal-root-ca.crt`。在当前 Mac 上 GUI 使用绝对路径 `/Users/mario/.local/share/cnpl/pveprod-10/internal-root-ca.crt`。六条连接的 Database 都是 `app`，schema 为 `app_data`。使用对应 Secret 的当前 `username`、`password`，生产口令已轮换。

| 连接名 | 本地端口 | `verify-full` 使用的 Host | User | Secret |
| --- | --- | --- | --- | --- |
| pg-test RW | 15432 | `pg-test-rw.data-test.svc.cluster.local` | `app_runtime` | `data-test/pg-test-runtime-auth` |
| pg-test RO | 15433 | `pg-test-ro.data-test.svc.cluster.local` | `app_ops` | `data-test/pg-test-ops-auth` |
| pg-platform RW | 25432 | `pg-platform-rw.data-prod.svc.cluster.local` | `app_runtime` | `data-prod/pg-platform-runtime-auth` |
| pg-platform RO | 25433 | `pg-platform-ro.data-prod.svc.cluster.local` | `app_ops` | `data-prod/pg-platform-ops-auth` |
| pg-app RW | 35432 | `pg-app-rw.data-prod.svc.cluster.local` | `app_runtime` | `data-prod/pg-app-runtime-auth` |
| pg-app RO | 35433 | `pg-app-ro.data-prod.svc.cluster.local` | `app_ops` | `data-prod/pg-app-ops-auth` |

### DBeaver

新建六个 PostgreSQL 连接。Main 填表中连接名、Port、User，Database 填 `app`。Host 填 `127.0.0.1`。SSL 页选 **Use SSL**，SSL Mode 填 `verify-ca`，CA Certificate 填绝对路径。驱动属性可核对 `sslmode=verify-ca` 与 `sslrootcert=<绝对路径>`。三个 RO 连接启用 **Read-only**。隧道由脚本提供，连接里的 SSH 页留空。 [DBeaver SSL 配置](https://dbeaver.com/docs/dbeaver/SSL-Configuration/) · [只读保护](https://dbeaver.com/docs/dbeaver/Managing-security-restrictions-for-database-connection/)

### DataGrip

新建六个 PostgreSQL Data Source。General 填同一组 Name、Host、Port、Database、User。SSH/SSL 页启用 **Use SSL**，Mode 选 **Verify CA**，CA file 填同一绝对路径。三个 RO 数据源在 Options 启用 **Read-only**。日常一个 RO 数据源保持一个连接，以适应三组 `app_ops` 的连接数上限。 [DataGrip SSL 与数据源配置](https://www.jetbrains.com/help/datagrip/data-sources-and-drivers-dialog.html)

### psql 与全名校验

IP 直连示例，口令由 `-W` 交互输入。

```bash
CA="$HOME/.local/share/cnpl/pveprod-10/internal-root-ca.crt"
psql -W "host=127.0.0.1 port=15432 dbname=app user=app_runtime sslmode=verify-ca sslrootcert=$CA"
psql -W "host=pg-test-ro.data-test.svc.cluster.local hostaddr=127.0.0.1 port=15433 dbname=app user=app_ops sslmode=verify-full sslrootcert=$CA"
```

`psql` 同时给出 `host` 和 `hostaddr` 即可校验服务全名。GUI 也可选择 `verify-full`。将以下六个全名加入本机 `/etc/hosts`，Host 改用表中全名，Port 沿用本地端口，DBeaver 的 SSL Mode 选 `verify-full`，DataGrip 选 **Full Verification**。 [PostgreSQL libpq TLS 校验](https://www.postgresql.org/docs/18/libpq-ssl.html)

```text
127.0.0.1 pg-test-rw.data-test.svc.cluster.local pg-test-ro.data-test.svc.cluster.local
127.0.0.1 pg-platform-rw.data-prod.svc.cluster.local pg-platform-ro.data-prod.svc.cluster.local
127.0.0.1 pg-app-rw.data-prod.svc.cluster.local pg-app-ro.data-prod.svc.cluster.local
```

## 实测

- PostgreSQL 上线验收覆盖六个端点的 `verify-ca` 和 `verify-full`，均协商 TLS 1.3。三条 RW 的 `pg_is_in_recovery()` 为 `f`、`transaction_read_only` 为 `off`，三条 RO 分别为 `t` 和 `on`。验收密码只经过子进程内存。
- VPN 隧道更新后，Mac 通过 `10.77.21.2 → 172.22.92.15` 重新验证六个端点的 `verify-full`、TLS 1.3 和主备状态。旧版共享端口转发可复现 `pg-test-ro` 的短连接退出中断另一条正在查询的连接。新脚本下同一双连接测试连续三轮通过。
- RO 隧道切到 ClusterIP 后，通过原来的 `15433`、`25433`、`35433` 各测试五条新连接，每组的两台备库均收到连接。另在 `15433` 验证两条并存的连接可分别使用不同备库，后续查询保持各自的后端进程。三条 RW 仍连各自的主库，六个端点均通过 `verify-full` 并协商 TLS 1.3。
- 两个 RabbitMQ 域名在内网 DNS 的 TCP 和 UDP 查询均返回 `172.22.92.201`。Mac 经 VPN 定向 VIP，用正式域名和内部 CA 验证页面 HTTP 200。admin 用正式解析通过页面、静态资源、原生网页登录会话及 `/api/overview`。匿名、错误口令及无管理权限的发布者均被拒绝。
- RedisInsight 3.10.2 的 Linux amd64 镜像使用 Harbor 摘要 `sha256:1d4ee8722307e6d052d7ff04c9cadd59ca5efedfdca817f39e29cea1b8b95607`，全部镜像层匿名回读校验通过。单副本在 `worker02` 就绪。移除 Basic Auth 后，admin 和 Mac VPN 经正式 TLS 主机名访问首页均返回 HTTP 200，响应无认证挑战。经用户授权确认首次条款，设置回读为遥测关闭、配置加密开启。两个预设连接 API 均返回 HTTP 200 并识别为 Cluster。
- RedisInsight 同 Pod 的 ioredis 验收覆盖每组六节点、三分片跨槽写读、MOVED 路由和证书校验。错误口令、错误 TLS 主机名、越权键及管理命令被拒绝。两条持久连接均回读到 `tls=1`、`verifyServerCert=1`、`connectionType=CLUSTER`，密码字段未发现明文。两组 Redis 的 ACL 逐节点加载保留了原集群 UID、节点 ID 和卷，两组三条已确认跨槽样本均读回。
- 三个入口在 `worker01` 均返回 403，伪造 `X-Forwarded-For` 仍返回 403。GitLab 到入口 TCP 443 超时。三个内网域名直达 PVE 公网地址时均在 TLS 握手被拒绝，公网 PostgreSQL、Redis、RabbitMQ 管理端口及 RedisInsight 后端端口均拒绝连接。新网络策略生效后，`data-test` 到生产的四个探针和 `data-prod` 到测试的三个探针仍全部被拒绝。
- 本机浏览器信任链与系统 DNS 保持原配置。Mac VPN 网页验收使用显式内部根 CA 与正式主机名定向 VIP，RabbitMQ 登录态通过实际网页所调用的 API 验收。
