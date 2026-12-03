# Stage 13 运维入口

## GitLab 虚盘读取限速

ProdPVE92 的 GitLab VM 913、Kubernetes VM 和三个 Ceph OSD 共用同一块 SATA SSD。2026-12-01 09:55–09:58 AST，三个 OSD 的 BlueStore 事务提交同时变慢，单项约 20 秒。宿主机物理盘读速约 504 MiB/s，其中约 496 MiB/s 来自 GitLab 虚盘，宿主机 I/O full PSI 峰值为 62.6%。GitLab 虚盘过去约六天的两分钟读取速率 P99 为 31.1 MiB/s。128 MiB/s 的上限为集中读取留出余量，并给同盘的其他 VM 留出 I/O 预算。迁移到独立物理盘后复核该上限。

在 ProdPVE92 以 root 运行。先完成当前 GitLab 灾备或大批量归档任务，再执行变更。现网入口为 `/root/.local/libexec/cnpl/gitlab-disk-io`，与本目录同名文件一致。

```bash
./gitlab-disk-io check
./gitlab-disk-io apply
./gitlab-disk-io check
```

入口只接受 VM 913 的既有系统盘 `local-lvm:vm-913-disk-1`，检查配置摘要，并使用 Proxmox 的在线磁盘限速。输出确认进程 PID、磁盘参数、QMP 读取上限及待应用配置。变更前后的快照保存在宿主机 `/root/.local/state/cnpl/pveprod-gitlab-disk-io/` 下。上线后从 admin 请求 GitLab 登录页，从管理端用 `git ls-remote` 核对内部仓库分支，并检查宿主机物理盘压力、Ceph OSD 延迟及下一次灾备状态。

需要回退时在同一宿主机运行 `./gitlab-disk-io rollback`，再确认 QMP 读取上限为 0。如果 VM 配置另有改动，先对比快照并保留其他人的设置。

Ceph 的 `BLUESTORE_SLOW_OP_ALERT` 用现网默认 24 小时窗口记录历史事件。查看最近一次慢操作日志、`ceph osd perf` 和排队请求以判断当前是否仍受影响。 [Ceph 健康检查](https://docs.ceph.com/en/tentacle/rados/operations/health-checks/#bluestore-slow-op-alert)

### 2026-12-01 23:46 AST 实测

- 物理盘 `/dev/sda` 的读速在故障窗口达到 504 MiB/s，`dm-17` 对应 `vm-913-disk-1`，同期读速为 496 MiB/s。三台存储 VM 的 OSD 盘和 GitLab 共用该盘，BlueStore KV 同步平均峰值为 8.76–9.35 秒。GitLab 审计发现同期有数个并发 `gitlab-rails runner -`，缺少当时的进程 I/O 记录，无法进一步确认具体脚本。
- QMP 回读 `bps-read=134217728`、`bps-write=0`。VM PID 始终为 `1299953`，待应用设置仍为 `balloon=0`。变更快照为 `20261202T034625.981886Z`。
- 通过 HTTPS 请求登录页 10 次，均返回 200，耗时 67–141ms。Git 访问 `platform-deploy` 的 `main` 和 `dev` 引用与变更前一致。对既有归档进行一次 256 MiB 直读，用时 1.902 秒，短时吞吐约 135 MiB/s。
- 受控读取后，三 OSD 均 up/in，88 个 PG 为 `active+clean`，三 OSD 在途请求均为 0，提交与应用延迟均约 1ms。最后一条 BlueStore 慢日志时间为 12 月 1 日 09:57:54 AST。若没有新事件，预计 12 月 2 日 09:58 AST 后窗口自然结束。
