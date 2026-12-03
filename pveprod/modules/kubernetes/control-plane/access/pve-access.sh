#!/usr/bin/env bash
set -euo pipefail
umask 077

readonly PRIVATE_NFT=/etc/nftables.d/pve-private.nft
readonly NETWORK_UNIT=cnpl-pve-network.service
readonly SITE=/etc/nginx/sites-available/cnpl-07-04-https
readonly ENABLED=/etc/nginx/sites-enabled/cnpl-07-04-https
readonly TLS=/etc/nginx/tls/cnpl-07-04
readonly CONSOLE_AUTH=/etc/nginx/console-auth-07-04.htpasswd
readonly STATE=/var/lib/cnpl-07-04-access
readonly ADDRESS=172.22.92.1
readonly PUBLIC_ADDRESS=125.94.244.47
readonly CONSOLE_HOST=console.k8s.internal.egon.top
readonly CONSOLE_CA=/etc/nginx/tls/cnpl-lab-root-ca.crt

fail() { echo "ERROR: $*" >&2; exit 1; }
usage() { echo "用法: pve-access.sh apply <stage-dir> | rotate-tls <tls-dir> <cluster-uid> | install-auth <hash-file> <cluster-uid> | update-nginx <stage-dir> | verify | rollback <cluster-uid>" >&2; exit 2; }

readonly TLS_FILES=(ca.crt "$CONSOLE_HOST.crt" "$CONSOLE_HOST.key" rancher.egon.top.crt rancher.egon.top.key)

check_tls_source() {
    local source="$1" file domain ca
    [[ -d "$source" && "$(stat -c %u:%a "$source")" == 0:700 ]] || fail "TLS 暂存目录须归 root 所有，权限为 0700。"
    for file in "${TLS_FILES[@]}"; do
        [[ -f "$source/$file" && ! -L "$source/$file" && "$(stat -c %u "$source/$file")" == 0 ]] ||
            fail "TLS 材料缺失或归属不符: $file"
    done
    for domain in "$CONSOLE_HOST" rancher.egon.top; do
        ca="$source/ca.crt"
        if [[ "$domain" == "$CONSOLE_HOST" ]]; then ca="$CONSOLE_CA"; fi
        [[ "$(stat -c %a "$source/$domain.key")" == 600 ]] || fail "$domain 私钥权限必须为 0600。"
        openssl verify -CAfile "$ca" -untrusted "$source/$domain.crt" \
            -purpose sslserver -verify_hostname "$domain" "$source/$domain.crt"
        diff -q <(openssl x509 -in "$source/$domain.crt" -pubkey -noout) <(openssl pkey -in "$source/$domain.key" -pubout)
    done
}

install_tls() {
    local source="$1" file
    for file in "${TLS_FILES[@]}"; do
        install -m 0600 -- "$source/$file" "$TLS/$file"
    done
}

check_console_auth() {
    local source="$1"
    [[ -f "$source" && ! -L "$source" && "$(stat -c %u "$source")" == 0 ]] ||
        fail "缺少 root 所有的面板口令哈希。"
    [[ "$(wc -l < "$source")" == 1 ]] && grep -Eq '^root:\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}$' "$source" ||
        fail "面板口令文件必须仅含 root 的 bcrypt 哈希。"
}

install_console_auth() {
    local source="$1" pending
    check_console_auth "$source"
    pending="$(mktemp "/etc/nginx/.cnpl-0704-auth.XXXXXXXX")"
    install -o root -g www-data -m 0640 -- "$source" "$pending"
    mv -Tf -- "$pending" "$CONSOLE_AUTH"
}

patch_firewall() {
    python3 - "$1" "$2" "$3" <<'PY'
from pathlib import Path
import re
import sys

path, output, action = sys.argv[1:]
source = Path(path).read_text()
rules = {
    "input": 'iifname "ppp*" ip saddr 10.77.21.0/24 ip daddr 172.22.92.1 tcp dport 443 ct state { new, established } counter accept comment "cnpl-07-04-https"',
    "forward": 'iifname "ppp*" oifname "vmbr1" ip saddr 10.77.21.0/24 ip daddr 172.22.92.11 meta l4proto { tcp, udp } th dport 53 ct state { new, established } counter accept comment "cnpl-07-04-dns"',
}
anchor = '        iifname "ppp*" drop\n'
for chain, rule in rules.items():
    pattern = rf"(?ms)(^    chain {chain} \{{\n)(.*?)(^    \}}\n)"
    found = list(re.finditer(pattern, source))
    if len(found) != 1:
        sys.exit(f"Cannot identify exact PVE {chain} chain.")
    match = found[0]
    body = match.group(2)
    if body.count(anchor) != 1:
        sys.exit(f"Cannot identify exact PPP deny rule in PVE {chain} chain.")
    marker = f"        # cnpl-07-04 {chain}\n        {rule}\n"
    if "cnpl-07-04 " in body and body.count(marker + anchor) != 1:
        sys.exit(f"Existing PVE {chain} rule changed outside the 07-04 installer.")
    body = body.replace(marker, "")
    if action == "add":
        body = body.replace(anchor, marker + anchor)
    source = source[:match.start(2)] + body + source[match.end(2):]
Path(output).write_text(source)
PY
}

check_target() {
    [[ "$(id -u)" == 0 ]] || fail "请在 ProdPVE92 上以 root 执行。"
    [[ "$(hostname -s | tr '[:upper:]' '[:lower:]')" == prodpve92 ]] || fail "PVE hostname 不符。"
    ip -o -4 address show dev vmbr1 | grep -Fq " inet $ADDRESS/24 " || fail "vmbr1 地址不符。"
    [[ -f "$PRIVATE_NFT" && ! -L "$PRIVATE_NFT" ]] || fail "$PRIVATE_NFT 缺失或为符号链接。"
    systemctl is-active --quiet "$NETWORK_UNIT"
    systemctl is-active --quiet nginx
    systemctl show "$NETWORK_UNIT" -p ExecReload --value | grep -Fq -- "-f $PRIVATE_NFT" ||
        fail "规则服务的重载入口不符。"
}

check_nginx() {
    local result
    if ! result="$(nginx -t 2>&1)"; then
        echo "$result" >&2
        return 1
    fi
    if grep -E 'conflicting server name.*(console\.k8s\.internal|rancher)\.egon\.top' <<<"$result"; then
        fail "Nginx 中已有同名虚拟主机。"
    fi
}

check_https() {
    local common=(
        --noproxy '*' --interface "$ADDRESS"
        --connect-timeout 4 --max-time 15 --silent --show-error
    )
    local path expected status
    while read -r path expected; do
        status="$(curl "${common[@]}" --cacert "$CONSOLE_CA" --resolve "$CONSOLE_HOST:443:$ADDRESS" \
            -o /dev/null -w '%{http_code}' "https://$CONSOLE_HOST$path")"
        [[ "$status" == "$expected" ]] || fail "PVE 到 $path 返回 HTTP $status，预期 $expected。"
    done <<'EOF'
/dashboard/ 200
/dashboard/c/main/nodes 200
/hubble/ 401
EOF
    [[ "$(curl "${common[@]}" --cacert "$TLS/ca.crt" --fail --resolve "rancher.egon.top:443:$ADDRESS" "https://rancher.egon.top/ping")" == pong ]] ||
        fail "PVE 到 Rancher /ping 验证失败。"
    echo "PVE 管理来源的 Headlamp、Hubble 和 Rancher /ping 检查通过。"
}

wait_for_https() {
    # Nginx reload returns before the new workers handle SNI connections.
    local attempt
    for attempt in {1..8}; do
        if (check_https && { [[ "${1:-}" != public ]] || check_public_https; }); then return 0; fi
        sleep 2
    done
    fail "Nginx 重载后面板 HTTPS 仍未就绪。"
}

check_public_https() {
    local path result
    local curl_options=(--noproxy '*' --silent --show-error --connect-timeout 4 --max-time 12)
    for path in /dashboard/ /dashboard/c/main/nodes /dashboard/clusters/main/api/v1/nodes /hubble/; do
        result="$(curl "${curl_options[@]}" --cacert "$CONSOLE_CA" --resolve "$CONSOLE_HOST:443:$PUBLIC_ADDRESS" \
            -o /dev/null -w '%{http_code}' "https://$CONSOLE_HOST$path")"
        [[ "$result" == 403 ]] || fail "公网 $path 返回 $result，预期 403。"
    done
    [[ "$(curl "${curl_options[@]}" --cacert "$TLS/ca.crt" --fail --resolve "rancher.egon.top:443:$PUBLIC_ADDRESS" https://rancher.egon.top/ping)" == pong ]] ||
        fail "公网 Rancher /ping 验证失败。"
    echo "公网 Headlamp、Hubble 已拒绝，Rancher /ping 通过。"
}

check_owned() {
    [[ -d "$STATE" && ! -L "$STATE" && -f "$STATE/cluster-uid" && ! -L "$STATE/cluster-uid" ]] ||
        fail "缺少本批 PVE 状态。"
    [[ -L "$ENABLED" && "$(readlink -- "$ENABLED")" == "$SITE" && -f "$SITE" && ! -L "$SITE" ]] ||
        fail "本批 Nginx 文件或链接归属不符。"
    grep -Fq '# Managed by pve-access.sh.' "$SITE" || fail "本批 Nginx 配置所有权标记缺失。"
    [[ -d "$TLS" && ! -L "$TLS" ]] || fail "本批 TLS 状态不符。"
}

check_firewall_active() {
    local active_rules
    active_rules="$(nft list table inet cnpl_pve_filter)"
    grep -F 'comment "cnpl-07-04-https"' <<<"$active_rules"
    grep -F 'comment "cnpl-07-04-dns"' <<<"$active_rules"
}

check_bundle() {
    python3 - "$1/ports.json" "$1/nginx.conf" <<'PY'
import json
from pathlib import Path
import re
import sys

ports_file, nginx_file = (Path(value) for value in sys.argv[1:])
record = json.loads(ports_file.read_text())
if not re.fullmatch(r"[0-9a-f-]{36}", record["clusterUID"]):
    sys.exit("Invalid staging cluster UID.")
ports = record["ports"]
nginx = nginx_file.read_text()
names = {"headlamp": "headlamp", "hubble-ui": "hubble_ui", "rancher": "rancher"}
if set(ports) != set(names) or len(set(ports.values())) != 3:
    sys.exit("Invalid staging console ports.")
for name, port in ports.items():
    if type(port) is not int or not 30000 <= port <= 32767:
        sys.exit("Invalid staging NodePort.")
    expected = rf"upstream cnpl0704_{names[name]} \{{\s+server 172\.22\.92\.104:{port} [^;]+;\s+server 172\.22\.92\.105:{port} [^;]+;\s+\}}"
    if not re.search(expected, nginx):
        sys.exit("Staging Nginx addresses or ports differ from the recorded Service.")
print(record["clusterUID"])
PY
}

restore_failed_apply() {
    local rc=$?
    trap - EXIT INT TERM
    if (( rc != 0 )); then
        echo "部署失败，正在撤销本批改动。" >&2
        set +e
        if [[ "$site_staged" == true ]]; then
            rm -f -- "$ENABLED" "$SITE"
            nginx -t && systemctl reload nginx
        fi
        if [[ "$firewall_installed" == true ]]; then
            cp -a -- "$work/original.nft" "$PRIVATE_NFT"
            nft -c -f "$PRIVATE_NFT" && systemctl reload "$NETWORK_UNIT"
        fi
        rm -rf -- "$STATE" "$TLS"
        if [[ "$auth_staged" == true ]]; then rm -f -- "$CONSOLE_AUTH"; fi
    fi
    rm -rf -- "$work"
    exit "$rc"
}

restore_failed_rollback() {
    local rc=$?
    trap - EXIT INT TERM
    if (( rc != 0 )); then
        echo "回退遇到错误，正在恢复本批变更前的入口。" >&2
        set +e
        if [[ ! -L "$ENABLED" ]]; then
            ln -s -- "$SITE" "$ENABLED"
        fi
        if [[ "$firewall_installed" == true ]]; then
            cp -a -- "$work/original.nft" "$PRIVATE_NFT"
            nft -c -f "$PRIVATE_NFT" && systemctl reload "$NETWORK_UNIT"
        fi
        nginx -t && systemctl reload nginx
    fi
    rm -rf -- "$work"
    exit "$rc"
}

case "${1:-}" in apply|rollback|update-nginx) [[ $# == 2 ]] || usage ;; rotate-tls|install-auth) [[ $# == 3 ]] || usage ;; verify) [[ $# == 1 ]] || usage ;; *) usage ;; esac
check_target
exec 9>/run/lock/cnpl-pve-07-04-access.lock
flock -n 9 || fail "其他 07-04 反代操作占用控制锁。"

case "$1" in
    apply)
        stage="$(realpath -e -- "$2")"
        check_tls_source "$stage"
        for file in nginx.conf ports.json; do
            [[ -f "$stage/$file" && ! -L "$stage/$file" && "$(stat -c %u "$stage/$file")" == 0 ]] ||
                fail "staging 文件缺失或归属不符: $file"
        done
        uid="$(check_bundle "$stage")"
        check_console_auth "$stage/console.htpasswd"
        if [[ -e "$STATE" || -L "$STATE" ]]; then
            check_owned
            [[ "$(<"$STATE/cluster-uid")" == "$uid" ]] || fail "活动的 07-04 入口属于其他集群。"
            cmp -s -- "$SITE" "$stage/nginx.conf" || fail "活动的 07-04 Nginx 配置不同，请按回退流程更换。"
            for file in "${TLS_FILES[@]}"; do
                cmp -s -- "$TLS/$file" "$stage/$file" || fail "活动的 07-04 证书材料不同，请按回退流程更换。"
            done
            cmp -s -- "$CONSOLE_AUTH" "$stage/console.htpasswd" || fail "活动的面板口令哈希不同。"
            check_https
            check_public_https
            check_firewall_active
            exit 0
        fi
        for path in "$SITE" "$ENABLED" "$TLS" "$CONSOLE_AUTH"; do
            [[ ! -e "$path" && ! -L "$path" ]] || fail "拒绝覆盖现有 $path。"
        done
        if ss -H -ltn 'sport = :443' | awk -v target="$ADDRESS:443" '$4 == target {found=1} END {exit !found}'; then
            fail "已有 443 私网显式监听，需先核对 Nginx 虚拟主机选择。"
        fi
        check_nginx
        work="$(mktemp -d /etc/nftables.d/.cnpl-07-04.XXXXXX)"
        cp -a -- "$PRIVATE_NFT" "$work/original.nft"
        firewall_installed=false
        site_staged=false
        auth_staged=false
        trap restore_failed_apply EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM
        patch_firewall "$work/original.nft" "$work/updated.nft" add
        cmp -s -- "$work/original.nft" "$work/updated.nft" && fail "暂存规则已有生效标记且缺少本批状态。"
        nft -c -f "$work/updated.nft"

        install -d -m 0700 -- "$TLS"
        install_tls "$stage"
        install_console_auth "$stage/console.htpasswd"
        auth_staged=true
        site_staged=true
        install -m 0644 -- "$stage/nginx.conf" "$SITE"
        ln -s -- "$SITE" "$ENABLED"
        check_nginx
        systemctl reload nginx
        wait_for_https public
        cmp -s -- "$work/original.nft" "$PRIVATE_NFT" || fail "PVE 防火墙配置发生并发变更。"
        install -m "$(stat -c %a "$PRIVATE_NFT")" -- "$work/updated.nft" "$work/install.nft"
        mv -- "$work/install.nft" "$PRIVATE_NFT"
        firewall_installed=true
        systemctl reload "$NETWORK_UNIT"
        check_firewall_active

        install -d -m 0700 -- "$STATE"
        printf '%s\n' "$uid" >"$STATE/cluster-uid"
        install -m 0600 -- "$stage/ports.json" "$STATE/ports.json"
        echo "ProdPVE92 07-04 HTTPS 和 VPN DNS 已启用。"
        ;;
    rotate-tls)
        check_owned
        [[ "$(<"$STATE/cluster-uid")" == "$3" ]] || fail "指定的集群 UID 不匹配。"
        source="$(realpath -e -- "$2")"
        check_tls_source "$source"
        backup="$(mktemp -d "$STATE/tls-before.XXXXXXXX")"
        cp -a -- "$TLS/." "$backup/"
        if ! (install_tls "$source" && check_nginx && systemctl reload nginx && wait_for_https); then
            install_tls "$backup"
            check_nginx
            systemctl reload nginx
            wait_for_https
            fail "本批 TLS 更新失败，已恢复上次配置。备份在 $backup"
        fi
        echo "ProdPVE92 07-04 TLS 已更新。上次证书备份在 $backup"
        ;;
    install-auth)
        check_owned
        [[ "$(<"$STATE/cluster-uid")" == "$3" ]] || fail "指定的集群 UID 不匹配。"
        install_console_auth "$2"
        echo "07-04 控制台口令哈希已安装。"
        ;;
    update-nginx)
        check_owned
        stage="$(realpath -e -- "$2")"
        [[ -d "$stage" && "$(stat -c %u:%a "$stage")" == 0:700 ]] || fail "Nginx 暂存目录须归 root 所有，权限为 0700。"
        for file in nginx.conf ports.json; do
            [[ -f "$stage/$file" && ! -L "$stage/$file" && "$(stat -c %u "$stage/$file")" == 0 ]] ||
                fail "Nginx 暂存文件缺失或归属不符: $file"
        done
        [[ "$(check_bundle "$stage")" == "$(<"$STATE/cluster-uid")" ]] || fail "Nginx 配置的集群 UID 不匹配。"
        cmp -s -- "$stage/ports.json" "$STATE/ports.json" || fail "Nginx 配置的 NodePort 与当前状态不匹配。"
        backup="$(mktemp "$STATE/nginx-before.XXXXXXXX")"
        cp -a -- "$SITE" "$backup"
        if ! (
            install -m 0644 -- "$stage/nginx.conf" "$SITE" && check_nginx && systemctl reload nginx &&
                wait_for_https public
        ); then
            install -m 0644 -- "$backup" "$SITE"
            check_nginx
            systemctl reload nginx
            fail "Nginx 更新失败，已恢复上次配置。备份在 $backup"
        fi
        echo "ProdPVE92 07-04 Nginx 已更新。上次配置在 $backup"
        ;;
    verify)
        check_owned
        check_console_auth "$CONSOLE_AUTH"
        check_nginx
        check_https
        check_public_https
        check_firewall_active
        ;;
    rollback)
        check_owned
        [[ "$(<"$STATE/cluster-uid")" == "$2" ]] || fail "指定的集群 UID 不匹配。"
        work="$(mktemp -d /etc/nftables.d/.cnpl-07-04.XXXXXX)"
        cp -a -- "$PRIVATE_NFT" "$work/original.nft"
        firewall_installed=false
        trap restore_failed_rollback EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM
        patch_firewall "$work/original.nft" "$work/updated.nft" remove
        nft -c -f "$work/updated.nft"
        rm -- "$ENABLED"
        check_nginx
        systemctl reload nginx
        cmp -s -- "$work/original.nft" "$PRIVATE_NFT" || fail "PVE 防火墙配置发生并发变更。"
        install -m "$(stat -c %a "$PRIVATE_NFT")" -- "$work/updated.nft" "$work/install.nft"
        mv -- "$work/install.nft" "$PRIVATE_NFT"
        firewall_installed=true
        systemctl reload "$NETWORK_UNIT"
        trap - EXIT INT TERM
        rm -- "$SITE" "$CONSOLE_AUTH"
        rm -rf -- "$TLS" "$STATE" "$work"
        echo "已回退本批 PVE TLS 反代和 PPP 规则。"
        ;;
esac
