# Day-2 运维门面

以下命令从 pveprod 根目录运行，也可用绝对路径从其他目录调用。全部 `--help`、`--dry-run` 完全离线，不访问网络/受控文件。Harbor、TLS、退场和 DR 默认只显示帮助或计划；OSD 无参数显示帮助。实际执行仍需维护窗授权与原有现场门禁。

| 脚本 | 运行节点 | 影响级别 / 门禁 | 模块实现 | 安全示例 |
| --- | --- | --- | --- | --- |
| [pg-tunnel.py](pg-tunnel.py) | Mac | status/check 只读本地状态及必要 ps；up/start 建立 VPN/SSH 转发，down/stop 改本地 supervisor | [Stage 10](../modules/storage-data/pg-tunnel) | `python3 ops/pg-tunnel.py status --dry-run` |
| [harbor-project.py](harbor-project.py) | admin/ops；计划可在 Mac | 默认计划；变更需 `--execute --confirm` 及固定主机/用户/DNS/HTTPS 校验 | [11](../modules/delivery/artifacts/harbor-projects.py)、[12](../modules/observability/artifacts/harbor_project.py)、[13](../modules/security-dr/artifacts/harbor_project.py) | `python3 ops/harbor-project.py --stage 12 --dry-run` |
| [expand-osd.sh](expand-osd.sh) | storage01–03/root；计划可在 Mac/admin | inspect 只读 VM；rescan/expand 变更存储，需 `--execute --confirm ACTION:osd.ID:FROM:TO` | [120→180](../modules/observability/storage/expand-osd-guest.sh)、第一步迁回的 180→210 | `bash ops/expand-osd.sh --from-gib 120 --to-gib 180 --dry-run expand 0` |
| [expand-osd-180-to-210.sh](expand-osd-180-to-210.sh) | 同上 | 固定容量薄包装；旧 inspect 用法保留，变更需补显式门禁 | [第一步来源记录](../../../platform-deploy/evidence/pve-test/2026-12-01-database-recovery/README.md) | `bash ops/expand-osd-180-to-210.sh --dry-run rescan 2` |
| [rotate-tls.py](rotate-tls.py) | admin/ops；计划可在 Mac | rgw/baseline --check 在线只读 UID/严格 TLS 信息；轮换需 `--execute --confirm rgw` 或 baseline | [RGW](../modules/observability/storage/rotate-rgw-tls.py)、[Baseline](../modules/security-dr/security/rotate-baseline-tls.py) | `python3 ops/rotate-tls.py rgw --dry-run` |
| [retire-baseline.py](retire-baseline.py) | admin/ops；计划可在 Mac | 默认离线；--check 是在线预检（SSH/临时验证）；实退场需 `--apply --confirm retire-baseline` | [Stage 13](../modules/security-dr/retire-baseline) | `python3 ops/retire-baseline.py --dry-run` |
| [dr-status.py](dr-status.py) | admin/ops；计划可在 Mac | 默认列表/计划；--check 才读现场，无备份创建、清理或节点变更动作 | [备份](../modules/security-dr/dr-backup/backup.py)、[Velero](../modules/security-dr/velero/verify.py)、[维护](../modules/security-dr/maintenance/README.md) | `python3 ops/dr-status.py node-preflight --dry-run` |

## Harbor 精确范围

| 选择 | 私有项目 | robot 与策略 |
| --- | --- | --- |
| --stage 11 | stage11-platform、stage11-smoke、baseline-java、baseline-spa | stage11-harbor-robots.json；7 项目机器人 + 3 system CI 发布机器人；CI 仅对指定目标 pull/push 并只读 platform；platform/Java/SPA charts/** 不可变，Java/SPA 自动扫描。 |
| --stage 12 | stage12-observability | stage12-harbor-robots.json；import=pull/push，read=pull，全部仓库 tag 不可变。 |
| --stage 13 | stage13-recovery | stage13-harbor-robots.json；同上权限，独立项目和文件。 |
| --project NAME | 单个私有本地项目 | 不创建 robot、不隐式加不可变/扫描策略，与 stage 互斥。 |

执行前由 owner 准备 0700 凭据目录和 0600 admin 凭据。secret 不输出、不自动轮换；远端账号存在但本地 secret 缺失时拒绝创建。新 secret 先原子保存再回读权限，保存失败由 owner 核查账号，不能自动删除/重建。

## OSD 保护与原版本对照

来源仅有 4 个起止容量与 2 个空闲空间断言不同。统一脚本按 GiB×2^30、固定 4 MiB 盘/LV 偏移计算，保留 node、OSD/PV UUID、FSID、by-id、VG 单 PV/单 LV、BlueStore main 标签、服务状态及失败恢复。

| profile | 磁盘字节 | LV 字节 | 必须空闲字节 |
| --- | --- | --- | --- |
| 120→180 | 128849018880 → 193273528320 | 128844824576 → 193269334016 | 64424509440 |
| 180→210 | 193273528320 → 225485783040 | 193269334016 → 225481588736 | 32212254720 |

先 rescan/pvresize，再单独 expand。停止 OSD 后依次执行 LV/BlueStore 扩展、标签验证、fsck、启动/验活；失败时仅明确读回旧 LV 大小才自动重启，已增长或未知状态保持停止。Ceph 健康、限定 noout 与 PVE 磁盘扩展仍由维护窗核实，CLI 不自动管理外部门禁。

第一步源文件 SHA-256 为 `ba6e9c075c86957b4e5ed2e7e6fbf063670a5ab628fe758fdb6f4cc9e7518aad`，基线原件在 `/tmp/pveprod-step2-baseline/original/ops/expand-osd-180-to-210.sh`。现旧文件是显式固定容量包装；原保护逻辑在统一实现中保留。12 个历史/统一脚本模拟对照覆盖两档成功及失败恢复。

## 兼容与检查边界

PG 保留 up/down/status、--identity，新增 start/stop/check 别名。status 不创建原状态目录/锁；up 保留 VPN、SSH host key、cluster UID 和六个回环转发生命周期。PG 的远端 kubeconfig 和委托旧脚本的 PKI/凭据仍固定；不支持的覆盖会在执行前拒绝，详见[路径契约](../lib/README.md)。

TLS --check 仅核对 UID 与证书链、hostname、序列和有效期，不替代完整轮换前检。轮换保留 RGW 的 Ceph/备份/daemon 门禁、Baseline 的 Secret UID/RV CAS 与回滚。Baseline 的 --collector 默认是既有 Stage 12 Watchdog 源。

旧退场 --dry-run 需要在线集群/SSH/Harbor 读取和临时规则验证，因此新 --dry-run 仅列范围和命令，--check 才委托旧在线预检。Velero 接棒依赖阻断和 Stage 10 身份校验保留。

DR status 投影 Velero 与备份 service/timer 字段；node-preflight 只看节点/PDB 元数据，不能当作维护放行。backup-verify 只调用已安装备份的 verify 分支（临时本地解密/etcd 校验，不改 S3）；velero-read-back --backup NAME 仅走 --read-back，不调用创建新代的默认/backup-only 分支。--check 需要既有 admin 运行依赖，本步只做 mock。

## 离线验收

```sh
make help
make lint
make test
make check-links
make harbor-plan STAGE=12
make retire-baseline-dry-run
make runbook
```

make pg-tunnel-status 只读 Mac 本地状态，不开 VPN/SSH。本步只在临时目录/mock 下验证。没有线上变更 Make target。完整边界见[第二步报告](../docs/step2-report.md)，分类见[第三步清单](../docs/step3-migration-preview.md)。

## 旧源码启动的 PG supervisor

同步前先在原 checkout 的原绝对路径执行旧 pg-tunnel down，确认进程与回环端口清理，再用新 ops/pg-tunnel.py up。新入口能识别旧命令和 instance；up/down 在同一旧命令锁内遇到它会拒绝，不自动发信号或重复建连接。若旧源码已经删除，须恢复同一路径的旧入口或由 owner 核对精确 PID/instance 后处理，不能把状态误判为已停止。见 [RUNBOOK 交接](../RUNBOOK.md#源码目录迁移与-pg-隧道交接)。
