# Day-2 Python 公共库

仅用标准库，导入不读取凭据、不访问网络、不执行主机命令。建议 Python 3.11+；原 DR 代码使用 `hashlib.file_digest`。Makefile 优先选择本机已有的受支持版本，也可 `make PYTHON=/path/to/python3`，不自动下载。

| 模块 | 接口与边界 |
| --- | --- |
| `paths.py` | `PveprodPaths.from_env(environ=None, home=None)`，从模块位置定位源码根，解析路径但不打开文件。 |
| `cmd.py` | `run_cmd(argv, timeout=60, dry_run=False, ...)` 返回 CompletedProcess，无 shell；`kubectl_cmd` 绑定 kubeconfig/请求超时，`ssh_cmd` 校验主机并逐参数引用。失败只报告类别/退出码，不回显 argv、stdin、stdout/stderr。 |
| `secrets.py` | `read_text/read_json/write_json/locked`；显式 `root=`，检查 owner/0700 目录/0600 普通文件，拒绝符号链接/越界，原子写与 fsync。锁是单独的上下文，不由 write_json 隐式获取。 |
| `harbor.py` | 延迟加载 Ansible helper，声明精确阶段配置；运行时用固定 HTTPS、禁代理/重定向、核对 robot 权限、原子保存凭据。 |
| `legacy.py` | admin/集群身份门禁、脱敏计划、旧流程委托；Python `-E -B` 保留原有 assert、回滚与信号流程。 |
| `check_links.py` | 本地文件与 Markdown 标题校验，支持仅验证指向跳转桩的历史反向引用。 |

## 路径契约

| 环境变量 | 属性 | 默认值 |
| --- | --- | --- |
| `CNPL_PVEPROD_ROOT` | `root` | 本库所在 pveprod 目录 |
| `CNPL_ADMIN_CHECKOUT` | `admin_checkout` | `~/cnpl-pveprod` |
| `CNPL_SECRETS_DIR` | `secrets_dir` | `~/.cnpl-secrets` |
| `CNPL_PKI_DIR` | `pki_dir` | `~/.cnpl-pki` |
| `CNPL_KUBECONFIG` | `kubeconfig` | `~/.kube/pveprod-07-04.conf` |

源码根和 admin checkout 独立解析。CLI 从 `root` 找到本次源码，不因缺少 `~/cnpl-pveprod` 而导入失败；`admin_checkout` 作为管理端 checkout 的独立声明供调用方使用，不自动替换源码根。测试可显式注入合成 home 与环境字典。

Harbor、原生 TLS/DR 读取采用新路径。委托的旧轮换/退场/备份核验仍有历史固定路径；覆盖值会被忽略时，门面在执行前拒绝并指出变量。PG 远端 kubeconfig 固定为 admin 路径，不能用 Mac 本地路径替换。详见 [ops 说明](../ops/README.md)。

## 凭据与日志

调用方预先创建私有目录，库不自动修订已有权限。用 `with locked(lock_path, root=root):` 包住读、改、`write_json`，避免并发丢失更新。原子替换失败保留旧代；Harbor 新 secret 在权限回读前保存，保存失败时拒绝自动重建。

`run_cmd(..., dry_run=True)` 不执行命令、不打印 env/stdin；遮蔽常见敏感选项、附加 header/user 值、URL 认证/查询和 `sensitive_values=`。自由位置参数的敏感值由调用方显式登记。返回的原始 stdout/stderr 供内部解析，不能直接写入日志；异常脱敏独立于登记机制。

[统一离线验收](../Makefile)只用临时目录、mock 和内存夹具，不读取真实凭据。
