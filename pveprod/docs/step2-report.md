# pveprod Day-2 门面 · 第二步报告（2026-12-03）

> 历史阶段记录；源码路径与本地链接已同步终态。第三步已执行，最终守恒、布局与交接以 [step3-report.md](step3-report.md) 为准；本文原验证结论仍属于记录当时。

本步只做本地顶层增量建设。infra-sre 和 pveprod 均没有 .git，因此使用初始文件 SHA-256、文件模式和路径清单保护历史资产；没有初始化 Git、提交或推送。

## 新增与更新

| 范围 | 交付 |
| --- | --- |
| 顶层文档 | RUNBOOK.md、UPGRADE.md；Stage 13 原位保留跳转桩与原章节锚点，防止历史 fragment 链接失效。更新 infra-sre/README.md 与 pveprod/README.md。 |
| 公共库 | lib/__init__.py、paths.py、cmd.py、secrets.py、harbor.py、legacy.py、check_links.py、README.md。零第三方运行依赖。 |
| 运维入口 | ops/pg-tunnel.py、harbor-project.py、expand-osd.sh、rotate-tls.py、retire-baseline.py、dr-status.py；原 expand-osd-180-to-210.sh 改为固定容量包装，更新 ops/README.md。 |
| 单测 | tests/test_lib_paths.py、test_lib_cmd.py、test_lib_secrets.py、test_ops_harbor_project.py、test_ops_expand_osd.py、test_ops_adapters.py、test_ops_cli_smoke.py、test_check_links.py。 |
| 验证辅助 | tests/run_offline.py、offline_guard.py、cli_probe.py；Makefile 提供自动帮助、test/lint/check-links 与只读/离线计划入口。 |
| 第三步准备 | docs/step3-migration-preview.md，按 01–13 分类实际常驻消费者、现态配置、恢复入口和历史候选。 |

使用说明：[ops](../ops/README.md)、[公共库](../lib/README.md)、[Makefile](../Makefile)、[第三步清单](step3-migration-preview.md)。原 README 的 5 个失效 arch/plan 链接在顶层导航更新时替换为当前运维、技术基线和存储入口，没有改写历史阶段文档。

## 基线和功能对应

初始历史清单 634 文件，193 个满足 shebang 或 .py/.sh 的脚本规则，其中 93 个有执行位；“188 个”不是本次统一计数。原始哈希/模式清单和两份手册、OSD 原件位于 `/tmp/pveprod-step2-baseline/`。

原四套测试先执行：Alloy 14、Dashboard 13、Webhook 9 全部通过；DR 留存测试直接执行因本机缺少 boto3 无法导入。统一 runner 对 DR 仅提供 boto3/botocore 的导入占位（禁止创建 client），执行原 test_retention.py 的原 MemoryS3 和备份算法；没有假造算法输出、跳过断言或修改 backup.py。真实 SDK/服务兼容性不由此覆盖。

Harbor 11 的 4 个私有项目、7 个 project robot 和 3 个 system CI robot，12/13 各自私有项目/import/read、凭据字段和文件名均精确保留。Stage 11 的 charts/** 不可变及 Java/SPA 扫描、12/13 的全仓库不可变保持一致。通用 --project 只管私有项目，不扩展其他权限。

OSD 两个来源仅 4 个容量常量、2 个 PV 空闲断言不同。120→180 与 180→210 的盘、LV、空闲空间按精确字节计算，保留 FSID、节点、OSD/PV UUID、by-id、单 PV/单 LV、BlueStore main 标签、fsck 和失败恢复。12 个旧/新模拟对照场景的退出码、正常 stdout、变更序列、最终状态一致。新增显式确认门禁和 rescan 前 LV 拒绝检查；没有声称危险动作在真实设备运行过。

PG 公共 up/down/status 与 --identity 保留；本地 status 不创建原状态目录/锁。TLS --check 是只读证书检查，完整轮换仍委托原脚本；retire --dry-run 为纯计划，--check 才调用原在线预检。DR 不调用 Velero 的创建分支，不自动运行含维护/恢复副作用的 worker 脚本。

## 离线验收

| 验证 | 最终结果 |
| --- | --- |
| `make lint` | 12 个 lib/ops Python 文件以 `-m py_compile` 验证，2 个 Shell 入口 `bash -n` 通过；字节码仅写临时目录。 |
| `make test` 新增测试 | 52/52：路径 4、命令 7、凭据 6、Harbor 8、OSD 9、适配器 14、CLI smoke 2、链接 2。 |
| 原 Alloy / Dashboard / Webhook / DR 留存 | 14/14、13/13、9/9、2/2；共 38 项，DR 使用上述 SDK 导入占位及原始 MemoryS3。 |
| 总计 | 90/90 通过，无跳过；最终 `make test` 退出码 0。 |
| `make check-links` | 114 个顶层/ops/docs/桩文档的文件与标题目标 + 9 个指向旧手册桩的历史反向链接，0 断链。 |
| CLI | 7 个公开入口（含旧 OSD 包装）全部 help 通过，两个 TLS profile / 三个 Harbor stage 等离线 dry-run 通过；从无关临时目录运行，无导入或 checkout 路径错误。 |
| Make 安全入口 | help、harbor-plan STAGE=12、retire-baseline-dry-run、runbook 通过。pg-tunnel-status 经临时状态/mock 单测与 make -n 展开验证，未读取本机生产 supervisor 状态。 |

最终测试日志为 `/tmp/pveprod-step2-baseline/final-tests.log`。上述 CLI smoke 只计为 2 个 unittest 方法，其内部逐一调用多个工具/参数；不把子用例重复累加为额外测试数。OSD 的 12 场景历史对照是另行模拟验证，不叠加至 90 项总计。

所有测试用 mock、命令替身和临时目录。Python runner 装有 socket/DNS、基础设施命令、真实受控文件访问门禁；OSD 测试使用闭合 PATH 的完整命令替身，不执行真实 LVM/Ceph/systemd/sysfs。帮助/预览测试从仓库外目录运行。

## 未触动边界

634 个历史文件最终逐一比较 SHA-256、模式及路径集合：632 个完全一致，仅两个 Stage 13 文档跳转桩内容按要求更新，零额外新增、零删除、零权限漂移。backup.py 的归档断言、delivery/reconcile.py 的跨目录导入、所有 systemd 单元及 install-* 文件、Ansible/CI/inventory 保持原位和初始内容/模式。比对摘要在 `/tmp/pveprod-step2-baseline/verification.json`。

没有 SSH、VPN、kubectl 集群访问、Ceph rescan/expand、TLS 轮换、Harbor API、读取真实 ~/.cnpl-secrets、~/.cnpl-pki 或 pveprod/.env。所有运维运行结果、集群健康、证书状态、备份可恢复性与实际升级都未在本步验收。

## 第三步预览与限制

第三步必须成组处理常驻代码、配置、安装器和消费者：DR 归档路径断言与生产器、Stage 12 reconcile→Stage 11 release-admin 及 analysis.yaml、systemd ExecStart/安装路径、Stage 08 对 Stage 07-06 acceptance 的导入。验证/安装名字不表示一次性，可重建/恢复能力不能仅按 stage 清空。

新门面中的动态状态读取采用路径库；仍委托原实现的操作拒绝会被忽略的路径覆盖。默认 admin checkout 只被解析为独立路径声明，不会擅自选择另一份源码。原操作的依赖、身份和维护窗授权仍是执行前提。完整分类与可归档候选见[第三步清单](step3-migration-preview.md)。
