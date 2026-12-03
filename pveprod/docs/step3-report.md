# pveprod 功能域迁移 · 第三步报告（2026-12-03）

本次只重整 infra-sre 内的仓库源码，没有连接真实基础设施、读取真实受控凭据或修改 platform-deploy。infra-sre 与 pveprod 均没有 Git 仓库，没有初始化、提交或推送。线上对象名、节点安装目录和 systemd 单位名保持原契约；本地离线验收不代表节点已经同步或生产恢复验证通过。

## 终态入口与文件守恒

[模块总览](../modules/README.md) · [冷启动顺序](../bootstrap/README.md) · [Day-2 门面](../ops/README.md) · [演练说明](../drills/README.md) · [历史索引](../records/README.md)

```text
pveprod/
  README.md RUNBOOK.md UPGRADE.md SELECTIONS.md Makefile
  modules/{host-network,vm-foundation,kubernetes,gateway,storage-data,delivery,observability,security-dr}/
  drills/ bootstrap/ records/ docs/
  lib/ ops/ tests/
  ansible/ ci/ inventory/       # 原位保留
```

迁移前完整清单在 `/tmp/pveprod-pre-step3-manifest.json`，原始只读副本在 `/tmp/pveprod-pre-step3-tree/`。本次实际基线为 **668 文件**：原 01–13、ansible、ci、inventory 共 634 文件，另有第二步门面及顶层文档等 34 文件。没有将空目录或 bytecode 缓存计作原始文件；未发现需要跳过读取的受控 .env。

| 原文件最终类别 | 原 634 范围 | 完整 668 范围 |
| --- | ---: | ---: |
| modules | 384 | 384 |
| drills | 10 | 10 |
| records | 44 | 44 |
| 原位保留 | 194 | 228 |
| 淘汰第二步临时跳转桩 | 2 | 2 |
| 合计 | 634 | 668 |

384 个原模块文件按域分布：host-network 22、vm-foundation 4、kubernetes 32、gateway 18、storage-data 12、delivery 117、observability 128、security-dr 51。新增域索引、验证 helper 和文档不挤占原文件去向。

原文件中 **571 个字节不变，95 个保留文件因路径/文档/必要兼容逻辑调整，2 个授权跳转桩淘汰**。所有 666 个保留文件都有唯一目标，权限位完全保持。新增 16 个文件后终态为 682 文件。8 个原 service/timer、12 份制品锁，以及非 Markdown 历史 JSON/TSV/TXT 证据逐项 SHA-256 一致。原 ansible.cfg、inventory/vms.yaml 与 CI 运行文件未改；Ansible DNS playbook 的 4 处仓库源引用改到 modules，host.yaml 仅更新记录链接注释，ci/README 仅更新文档链接。

完整逐文件旧→新路径、模式、前后 SHA-256、修改原因见 [step3-file-map.json](step3-file-map.json)；所有内容变化单列 [step3-changed-files.md](step3-changed-files.md)。原 01–13 根目录已迁空并移除，未用软链伪装保留。

## 四组耦合修复

### 1. DR 归档双格式

[artifact_locks.py](../modules/security-dr/dr-backup/artifact_locks.py) 收集 modules 及原位公共目录的全部 *.lock.json / artifacts/*.tsv。生产器在创建目标文件前强制检查当前 **12 份必需锁**，生成后再次校验；以后新增的其他合规锁继续收录。读取端分别接受：

- 历史格式：pveprod/12-observability/artifacts 与 pveprod/13-security-and-recovery/artifacts，两域 6 份原 TSV 必须完整非空。
- 新格式：pveprod/modules/ 下完整的 12 份已知必需锁，包括 delivery 的三个 TSV、Argo CD/Rollouts materials 锁及 Metrics Server 锁。

不接受混搭、缺件、空成员、重复成员、危险路径、符号链接/稀疏文件、损坏 gzip/tar 或异常尾部。外层下载内容 SHA、GPG/签名、精确 manifest/成员校验及先新后删代码门禁保留。

deploy 和 install-admin 将 helper 与 verifier 成组部署到原 `/usr/local/libexec/cnpl-stage13-dr-backup/`；单位名、collect/PVE 导出、S3 身份、桶、运行目录不变。11 项兼容测试覆盖旧/新成功、全部必需锁逐个缺失、生产端拒绝、损坏和完整模拟远端读回。用迁移前实际锁重建旧布局、用新生成器重建新布局，各 12 成员，按映射逐项内容哈希一致。**未读取线上历史加密包。**

### 2. 跨模块导入

修复 Gateway→MetalLB acceptance/metallb→共享 Helm，CSI→共享 Helm，观测 reconcile→delivery release-admin/control，Rancher 审计→delivery data-boundary，Prometheus↔security-dr recovery rules，Velero Alloy→实际 Alloy/stellar_policy 加载。reconcile 保留相邻 analysis.yaml，控制面/访问/Helm 入口正确回到原位 Ansible、CA 和原导出边界。原安装树里的 data-boundary 等目标不替换成仓库目录。

### 3. 常驻源码与渲染

14 项导入/渲染测试使用真实 PyYAML，不用简化解析器代替。五组迁移前后结构与规范化 SHA-256 完全一致：Alloy（含 Redis 源码挂载）、Velero retention、Prometheus 常态/退场规则、Mihomo 普通/受控出网、自愈执行器及 webhook 源码。安装器的相邻输入与原 node 目标另有静态断言；所有原 service/timer 字节不变。

独立 S3 演练改为显式读取 Gateway/RGW 两个模块，且在任何主机/集群/恢复 timer 操作前检查两文件非空可读。学习 setup 仍导入真实共享 cluster checks。两个演练路径测试不执行演练动作。fault-window 仍被 Watchdog/Loki 核验调用，留在模块中；API failover、CSI/MetalLB acceptance 同样因调用关系保留并由 drills 索引解释。

### 4. 门面、验证与安全边界

ops 委托切到 modules，公共库暴露模块路径，四套原回归测试切换到新目录。make lint 覆盖 lib/ops/modules/drills 的 Python、Shell 与无后缀脚本，只编译/检查语法。make test 使用已安装的 Python/PyYAML 或 warm uv cache，强制 offline/no-python-downloads。make check-links 扫描顶层及全部模块、演练、重建、历史与文档。

PG 状态识别旧源码启动的 PID/完整 instance；新 up/down 在原 command.lock 内遇到旧 supervisor 或锁占用但身份不明时拒绝，不重复建连接或自动给旧进程发信号。同步前先在原 checkout 的原绝对路径执行旧 pg-tunnel down，再切换至 ops。egress 的本地订阅/生成物忽略规则也切换到新 modules 路径，未读取其真实内容。

## 离线验收与旧路径审计

| 验证 | 最终结果 |
| --- | --- |
| `make lint` | 117 个 Python 文件编译、65 个 Shell 文件语法检查通过；不执行源码入口。 |
| `make test` 第二步测试 | 原 52 项全部保留并通过。 |
| 第三步新增 | 34 项：DR 11、跨模块导入/渲染 14、迁移完整性 5、旧 PG 进程 2、演练路径 2。 |
| 四套原有回归 | Alloy 14/14、Dashboard 13/13、Webhook 9/9、DR 留存 2/2。 |
| 总计 | **124/124，通过，无跳过**，make test 退出码 0。 |
| `make check-links` | 771 个本地文件/标题目标，0 断链（含全部顶层、bootstrap、modules、ops、drills、records、lib、docs）。 |
| ops CLI | 7 个公开入口（含旧 OSD 包装）的 --help、离线 --dry-run 及两 TLS/三 Harbor profile 均通过仓外临时目录冒烟。 |
| 文件与标识 | 666 个保留文件路径/模式逐项通过；8 单位、12 锁和非 Markdown 历史证据内容一致。 |

最终日志为 `/tmp/pveprod-step3-final-tests.log`。原 DR 回归继续使用 SDK 导入占位和 MemoryS3；新增归档完整读回用 mock GPG/OpenSSL/etcd，不代表密码学或线上恢复验收。实际渲染采用缓存中的真实 PyYAML 6.0.4，五组结构/规范化哈希对照已写入 reference-map 的 renderEquivalence 字段，供审阅。

迁移前旧根路径匹配 236 行：158 行源/文档引用已改、39 行历史记录引用按历史上下文处理（可点击链接仍修复）、39 行属于保留的线上标识/历史数字。详见 [step3-reference-map.json](step3-reference-map.json)。

严格扫描 Python/Shell/无后缀/YAML/Makefile 中旧阶段源码名，剩余 9 行均为白名单：DR 旧格式前缀 2 行、PG 旧 supervisor 识别 1 行、兼容/退役测试夹具 5 行、inventory 中指向 records 的历史注释 1 行。没有执行路径继续依赖已删根目录。宽数字匹配还会命中 stage12-observability、cnpl-stage13-*、UUID、版本及日期等原线上标识，不能机械替换。

## 同步后的轻量交接

本次没有执行下面任何节点动作：

1. **PG：先停旧、再同步、再启动。** 原工具以源码真实路径识别进程，不能用另一个路径的副本执行 down。若旧文件已被同步删掉，应恢复同一路径的旧入口或由 owner 核对 PID/instance 与端口。新门面故意不替 owner 杀旧 PID。
2. **admin checkout：同步完整相对布局。** modules、lib、ops、ansible、ci、inventory 同步为一套，保留既有 collections/凭据和节点已安装副本；不要将仓库源码移动理解为线上安装已完成。所有现有单位名、安装目录和对象标识保持原值。
3. **DR：同窗更新且保留匹配回退集。** 等当前备份完成后，按原维护窗协调 timer，成组安装双格式读取器/helper 和新锁包，保持签名信任与密钥来源。先用显式只读 verify 验明已有代，再进入下一轮生成/留存。若唯一远端副本已用新格式，回滚时保留双格式读取器，或先独立验明旧格式副本；旧 reader 不能读取新前缀。
4. **演练：原门禁继续有效。** storage-vm-outage 的 size=120G 是历史硬门禁，本次未放宽；check-s3-independence 仅适用于原初始试验网关；DLQ/发布/学习仍需独立授权和清理。没有通过真实故障来验收目录迁移。

## platform-deploy 外部引用（只读发现，未修改）

未发现指向旧目录的可点击 Markdown 文件链接；发现历史正文/代码中的旧路径，建议该仓库 owner 后续按历史引用策略处理：

| platform-deploy 文件与初始行 | 旧引用 → 当前来源 |
| --- | --- |
| docs/history/pve-test-bootstrap/PLAN-PVE-TEST.md:268 | 12-observability/cluster-alloy/render.py → modules/observability/cluster-alloy/render.py |
| docs/history/pve-test-bootstrap/PROMPTS-PVE-TEST.md:48 | 13-security-and-recovery/RUNBOOK.md → 顶层 RUNBOOK.md |
| 同文件:80 | 10-storage-and-data/records/2026-11-26-10-stateful-data.md → records/10-storage-and-data/2026-11-26-10-stateful-data.md |
| 同文件:112、127 | 11-delivery-platform/ci/release.yml → modules/delivery/ci/release.yml |
| 同文件:149 | 09-network-and-gateway、11-delivery-platform/gitops/gateway.py → modules/gateway、modules/delivery/gitops/gateway.py |
| 同文件:284 | 11-delivery-platform/baseline-spa/{Dockerfile,nginx/default.conf} → modules/delivery/baseline-spa 下相同文件 |
| 同文件:382 | 12-observability/cluster-alloy/render.py、prometheus/rules.yaml → modules/observability 下相同文件 |

仍有效的 ops/expand-osd-180-to-210.sh 引用不需变动。没有跨仓库改动、SSH/VPN、kubectl 线上请求、安装/部署/演练、TLS/存储变更、Harbor/S3 API 或真实凭据读取。结果只证明本地文件完整、路径可解析与夹具行为一致。
