# Argo CD 管理面

从登记的 admin VM 以 `ops` 身份执行。安装脚本核对 kube-system UID 和 Gateway VIP。物料来自随目录交付的 Harbor [摘要锁](materials.lock.json)。

```bash
./stage install materials.lock.json
```

Harbor 机器人由物料同步流程维护，仓库凭据通过 `oci-baseline-java` 和 `oci-baseline-spa` 限定到应用 OCI 路径前缀。Argo CD 对 GitLab 与 Harbor 信任第 06 步内部根 CA。凭据、私钥和引导口令由 admin 的受限目录与 Kubernetes Secret 管理。

等 Gateway 和 HTTPRoute 就绪后，从 admin 的 pveprod Ansible 入口执行 `ansible-playbook playbooks/k8s-access-dns.yml`。入口为 `https://argocd.k8s.internal.egon.top/`，内网 DNS `172.22.92.11`、VIP `172.22.92.201`。客户端信任第 06 步内部根 CA。管理 VPN 和 admin 访问使用同一根路径。

Cilium 以实测连接地址追加 X-Forwarded-For。边缘代理从可信 ingress 身份接收请求，检查最后一跳附加的客户端地址，仅允许 `172.22.92.15` 和 `10.77.21.0/24`。Gateway 按 BackendTLSPolicy 验证代理证书，代理按服务域名验证 Argo CD 的证书。CLI 使用以下命令，明确提供第 06 步根 CA 并跳过原生 gRPC 传输的自动探测。实际认证请求继续执行 TLS 证书与主机名验证。

```bash
argocd login argocd.k8s.internal.egon.top --grpc-web --skip-test-tls \
  --server-crt "$HOME/.cnpl-pki/root/ca.crt" \
  --username admin --password "$(cat "$HOME/.cnpl-secrets/stage11-argocd/admin.password")"
```

当前禁用 Dex/SSO，`admin` 是唯一本地登录账号；安装阶段由 `stage install` 生成 48 字节随机口令写入 admin 跳板机的 `~/.cnpl-secrets/stage11-argocd/admin.password`（同目录保存 CLI/API 令牌 `api-token`），并以 bcrypt 哈希直接写入 `Secret/argocd-secret`（集群中不保留 `argocd-initial-admin-secret`）。

应用通过各自 AppProject 授权，资源归属使用 Argo CD 注解（`argocd.argoproj.io/tracking-id`）配合 `FailOnSharedResource=true` 跟踪。星垣测试环境（`AppProject/ziwei-test` → 命名空间 `ziwei-test`）按共享底座与业务域拆分为 `ziwei-test-foundation`（`overlays/pve-test/foundation`）与 `ziwei-test-<业务域>`（`overlays/pve-test/apps/<业务域>`），由 Prometheus `StellarTestArgoCDOutOfSync` 规则统一匹配 `ziwei-test-.+` 监控失步状态。

`./stage verify` 检查 HTTPRoute 和管理 HTTPS。紧急下线入口使用 `./stage withdraw`，仅移除 Argo CD 自己的 Gateway listener 和 HTTPRoute。保留 Argo CD 应用、CRD、Secret、数据与同步状态。恢复入口时执行 `./stage edge materials.lock.json`，随后执行 `./stage verify`。
