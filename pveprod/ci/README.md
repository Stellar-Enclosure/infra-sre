# pveprod CI 制品源

Runner 和任务镜像由第 11 步部署。将本目录与 `../ansible/roles/repo_client/files/configure_build_clients.py` 一起放进可信 CI 工具包或工作副本。构建镜像需信任内网 CA，任务以项目级凭据或注入的 Nexus 只读凭据消费依赖。发布凭据在对应发布任务单独注入。

```bash
source pveprod/ci/dependencies.sh
# Maven、Gradle、npm/pnpm/Yarn、pip、Go、RubyGems/Bundler、Ansible Galaxy 使用本次任务的 Nexus 配置。
# .NET 使用 dotnet restore --configfile "$CNPL_NUGET_CONFIG"。
```

`CNPL_NEXUS_PASSWORD` 由 CI 的 masked 变量注入。默认生成目录位于任务临时目录，任务结束后随执行环境回收。不要将生成目录放入构建缓存、制品或镜像。Gradle Wrapper 的 `distributionUrl` 指向 `https://nexus.svc.internal.egon.top/repository/gradle-distributions/gradle-<版本>-bin.zip`，保留分发文件的 SHA-256 校验。CI 配置为支持按主机认证的 Wrapper 提供 Nexus 凭据。旧 Wrapper 可由可信构建镜像预装对应 Gradle 版本。已有 npm 锁文件及项目级源配置需要核对实际 tarball URL，登记在 Nexus 代理组的依赖才能从该组消费。

Runner、helper 及 BuildKit 镜像使用显式 Harbor 路径。Dockerfile 的 `FROM`、外部 `COPY --from` 与 `# syntax` 同样使用 Harbor 地址，例如 `harbor.k8s.internal.egon.top/proxy-dockerhub/library/node:<tag>`。构建缓存和输出镜像也指向 Harbor 的已授权项目。构建任务启用 [BuildKit 镜像源策略](buildkit-source-policy.json)：

```bash
buildctl-daemonless.sh build \
  --frontend dockerfile.v0 --local context=. --local dockerfile=. \
  --source-policy-file pveprod/ci/buildkit-source-policy.json \
  --output "type=image,name=${HARBOR_IMAGE},push=true"
```

新接入的 Runner 用冷缓存验证一次 npm/pip/Maven 或相应语言的实际下载、镜像推送和对公网基础镜像的拒绝，并在任务日志关闭命令追踪及输出凭据。
