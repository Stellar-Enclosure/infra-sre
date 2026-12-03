# Rancher 与 Fleet 学习验收

从此目录执行以下命令。管理员用 `~/.kube/pveprod-07-04.conf` 维护本练习边界。Rancher 里操作的用户及发布凭据均单独登记。

## 学习项目、用户与 Helm

1. 以 admin VM 的 `ops` 执行 `./setup.py prepare`。确认 Rancher 的 local 集群出现 `rancher-learn` 项目及两个学习 namespace，配额和 Restricted Pod Security 已启用。
2. 在 Rancher 创建一个全局 **User-Base** 的本地用户，在 `rancher-learn` 项目将该用户添加为 **Read Only** 成员。在学习账号会话确认只能看到被授权的项目。记录其 `u-...` ID，执行 `./setup.py bind-learner u-实际ID`，使该用户可在 `rancher-learn-helm` 管理示例 release。通过 Rancher 获取该用户的短期 kubeconfig，以 `0600` 保存，使用登录信任的 CA。 [Rancher 全局角色](https://ranchermanager.docs.rancher.com/how-to-guides/new-user-guides/authentication-permissions-and-global-configuration/manage-role-based-access-control-rbac/global-permissions) · [项目成员](https://ranchermanager.docs.rancher.com/how-to-guides/new-user-guides/add-users-to-projects)
3. 用受限用户安装、升级、回退。以下示例以首次 revision 1 为起点。每次记录 Deployment 环境变量及发布历史，浏览器核对 workload 视图。

```bash
kcfg=/path/to/learner-kubeconfig
chart=./07-04/chart
helm="$HOME/.local/bin/helm"
"$helm" upgrade --install cnpl-learn-web "$chart" --kubeconfig "$kcfg" \
  -n rancher-learn-helm --wait=legacy --timeout=3m
"$helm" upgrade cnpl-learn-web "$chart" --kubeconfig "$kcfg" \
  -n rancher-learn-helm --set-string message=revision-2 --wait=legacy --timeout=3m
"$helm" rollback cnpl-learn-web 1 --kubeconfig "$kcfg" \
  -n rancher-learn-helm --wait=legacy --timeout=3m
"$helm" history cnpl-learn-web --kubeconfig "$kcfg" -n rancher-learn-helm
kubectl --kubeconfig "$kcfg" -n rancher-learn-helm get deployment cnpl-learn-web \
  -o 'jsonpath={.spec.template.spec.containers[0].env[0].value}{"\n"}'
kubectl --kubeconfig "$kcfg" auth can-i create deployments -n rancher-learn-fleet
kubectl --kubeconfig "$kcfg" auth can-i list secrets -n kube-system
```

`message` 预期恢复为 `revision-1`，最后两条权限检查预期为 `no`。

## Fleet

1. 在内部 GitLab 的独立学习仓库提交本目录下 `07-04/`。为该仓库创建只读 deploy 凭据，保存在 `fleet-local` 下独立的 `kubernetes.io/basic-auth` Secret。Secret 只授予该仓库读取。记录已审阅的完整 commit SHA。使用 GitLab 内部域名和受信任 CA。
2. 以 admin VM 的 `ops` 执行 `./setup.py fleet https://gitlab.svc.internal.egon.top/<group>/<repo>.git <commit-sha> --secret <git-secret>`。Fleet 使用独立 ServiceAccount，只在 `rancher-learn-fleet` 获得示例 release 的写权限。该入口也对其兄弟 namespace、`default` 和 `kube-system` 检查授权拒绝。Fleet 负责 `cnpl-fleet-web`，直接 Helm 练习负责 `cnpl-learn-web`。 [Fleet GitRepo](https://fleet.rancher.io/0.16/reference/ref-gitrepo) · [Fleet ServiceAccount 作用域](https://fleet.rancher.io/0.16/explanations/namespaces)
3. 用受控 kubeconfig 检查 `fleet-local` 的 `GitRepo/cnpl-0704-learning` 与对应 Bundle，确认引用 commit、Ready 和目标 namespace。检查 `rancher-learn-fleet` 中 `Deployment/cnpl-fleet-web` 已就绪，环境变量为 `fleet-07-04`。记录实际 revision、镜像摘要与失败事件。改动应用时只更新学习仓库并提交新 SHA。

记录项目、用户、两个 namespace 和 GitRepo 的 ID/UID。清理顺序为卸载 Helm 练习 release、删除本练习 GitRepo 并等待 Fleet release 清理、移除两个学习 namespace 与 Fleet ServiceAccount、移除本练习项目/用户和 Git Secret。清理对象以此记录及 `app.kubernetes.io/part-of=cnpl-0704-learning` 标记核定。
