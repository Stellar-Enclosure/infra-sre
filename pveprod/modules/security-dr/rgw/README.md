# 第 13 阶段 RGW 备份目标

`storage02` 上的 Ceph RGW 通过 `https://s3.svc.internal.egon.top`（`172.22.92.107:443`）提供 S3。访问使用 `us-east-1`、path style 及 `admin:/home/ops/.cnpl-pki/root/ca.crt` 进行严格 TLS 校验。

**受单机资源限制，与集群同 PVE/SSD 故障域。** 两个隔离桶提供恢复演练和配额隔离，整机或 SSD 丢失时也会失去这两份副本。迁移到物理异机时，在备份消费者的受控配置中切换 endpoint、bucket、CA 和 credentials。

| Bucket | 配额 | 运行凭据路径（admin） |
| --- | ---: | --- |
| `cnpl-13-dr-backup` | 10 GiB | `/home/ops/.cnpl-secrets/stage13-rgw/cnpl-13-dr-backup.json` |
| `cnpl-13-velero` | 8 GiB | `/home/ops/.cnpl-secrets/stage13-rgw/cnpl-13-velero.json` |

运行凭据文件为 `ops:ops`、`0600`，JSON 字段为 `access_key` 和 `secret_key`。每个桶的所有者使用 `owners/` 中的独立凭据，运行组件只读取自己的运行凭据。Velero 通过其受控 Secret 读取 AWS shared credentials 格式。桶为私有 ACL，运行身份具备自身桶的对象读取、上传、删除及分片上传权限。版本管理与生命周期规则均未配置，删除由第 13 阶段各自的备份流程在新备份通过校验后执行。配额须同时容纳两代，加密归档与 Velero 建议单代分别留在 5 GiB 和 4 GiB 以下，并为其他对象留出余量。

## 执行与复验

在 `ops@admin` 上使用已安装的 Python 3 和 boto3，执行受控副本。

```bash
stage="$HOME/.local/state/cnpl/pveprod-13/rgw"
python3 -B "$stage/reconcile.py" preflight
python3 -B "$stage/reconcile.py" reconcile
python3 -B "$stage/reconcile.py" verify
```

`preflight` 核对 Kubernetes 与 Ceph 身份、六个原有桶及 Ceph 容量。仓库中的 [reconcile.py](reconcile.py) 为部署源。若已有目标的桶所有权、版本管理、ACL 或策略配置出现漂移，脚本退出。核对配置来源和现有备份后再处理。复验只在两个桶创建并清理带随机标识的探测对象及分片，对既有桶仅发出访问探测。

## 现场记录

2026-11-26 11:16 AST 在 `admin` 重验，两桶和两套独立运行凭据通过。

- Ceph 20.2.5，RGW 在 `storage02` 运行，Ceph 最终回读 `HEALTH_OK`。计入所有 RBD 承诺、RGW 配额和 6 GiB 恢复预留，每 OSD 投影 147.91 GiB，距 153.00 GiB nearfull 线约 5.08 GiB。
- 两个运行身份各自在自身桶完成 strict TLS Head、Put、Get、List、Delete 和分片上传、读取分片列表、终止上传，探测对象和上传均已清理。匿名读取和运行身份读取桶策略或生命周期配置均返回 403。
- 两个运行身份各对对方桶及六个既有桶分别执行 HeadBucket、ListObjects。共 28 次均返回 403。既有桶为 `business-files`、`cnpl-10-pg-app`、`cnpl-10-pg-platform`、`cnpl-10-pg-test`、`cnpl-12-loki`、`cnpl-12-tempo`。
- 管理端四个凭据文件回读为 `ops` 所有，权限 `0600`。验收输出仅记录路径、权限和结果。

[Ceph Tentacle RGW 配额](https://docs.ceph.com/en/tentacle/radosgw/admin/#quota-management) · [Ceph 桶策略](https://docs.ceph.com/en/latest/radosgw/bucketpolicy/) · [Velero AWS 插件的 S3 兼容性](https://github.com/velero-io/velero-plugin-for-aws#non-aws-s3-compatible-provider-known-issues-with-plugin-v113x-aws-sdk-go-v2)
