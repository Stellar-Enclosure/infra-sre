#!/usr/bin/env bash
# Run each mode from its named, distinct source network.
set -euo pipefail

fail() { echo "ERROR: $*" >&2; exit 1; }
usage() {
    echo "用法: verify-access.sh vpn <system|CA> [ports.json] | admin <system|CA> | public <system|CA> <PVE 公网 IPv4> | worker <system|CA> <ports.json>" >&2
    exit 2
}

mode="${1:-}"
ca="${2:-}"
[[ "$ca" == system || -r "$ca" ]] || usage
pve=172.22.92.1
dns=172.22.92.11
curl_flags=(--noproxy '*' --silent --show-error --connect-timeout 4 --max-time 12)

expect_status() {
    local expected="$1" url="$2" result
    local tls=()
    if [[ "$ca" != system && "$url" == https://console.k8s.internal.egon.top/* ]]; then
        tls=(--cacert "$ca")
    fi
    shift 2
    result="$(curl "${curl_flags[@]}" "${tls[@]}" -o /dev/null -w '%{http_code}' "$@" "$url")"
    [[ "$result" == "$expected" ]] || fail "$url 返回 $result，预期 $expected。"
}

verify_nodeport_denial() {
    local ports_file="$1" nodeports infra port result
    nodeports="$(python3 - "$ports_file" <<'PY'
import json
import sys
with open(sys.argv[1]) as handle:
    ports = json.load(handle)["ports"]
if set(ports) != {"headlamp", "hubble-ui", "rancher"} or len(set(ports.values())) != 3:
    sys.exit("Invalid console ports record.")
if any(type(port) is not int or not 30000 <= port <= 32767 for port in ports.values()):
    sys.exit("Invalid NodePort in console ports record.")
print("\n".join(map(str, ports.values())))
PY
)"
    for infra in 172.22.92.104 172.22.92.105; do
        while read -r port; do
            result=0
            curl --noproxy '*' --silent --connect-timeout 2 --max-time 3 -o /dev/null "http://$infra:$port/" || result=$?
            case "$result" in
                7|28) ;;
                *) fail "访问 $infra:$port 返回非拒绝结果（curl $result）。" ;;
            esac
        done <<<"$nodeports"
    done
    echo "$mode：六条直连 NodePort 路径均被拒绝。"
}

case "$mode" in
    vpn|admin)
        if [[ "$mode" == vpn ]]; then
            [[ $# == 2 || $# == 3 ]] || usage
            if command -v route >/dev/null && [[ "$(uname -s)" == Darwin ]]; then
                route -n get "$pve" | grep -Eq 'interface: ppp[0-9]+' || fail "PVE 地址未走 VPN PPP 路由。"
                route -n get "$dns" | grep -Eq 'interface: ppp[0-9]+' || fail "内部 DNS 未走 VPN PPP 路由。"
            else
                ip route get "$pve" | grep -Eq ' dev ppp[0-9]+ ' || fail "PVE 地址未走 VPN PPP 路由。"
                ip route get "$dns" | grep -Eq ' dev ppp[0-9]+ ' || fail "内部 DNS 未走 VPN PPP 路由。"
            fi
        else
            [[ $# == 2 ]] || usage
            ip -o -4 address show | grep -Fq ' inet 172.22.92.15/24 ' || fail "admin 来源应为 172.22.92.15。"
        fi
        for host in console.k8s.internal.egon.top rancher.egon.top; do
            for transport in +notcp +tcp; do
                answer="$(dig +short +time=2 +tries=1 "$transport" "@$dns" "$host" A)"
                [[ "$answer" == "$pve" ]] || fail "$host 在 $transport 上返回非预期地址。"
            done
        done
        # No --resolve here. The client system resolver must be using the internal DNS path.
        expect_status 308 https://console.k8s.internal.egon.top/dashboard
        expect_status 200 https://console.k8s.internal.egon.top/dashboard/
        expect_status 200 https://console.k8s.internal.egon.top/dashboard/c/main/nodes
        expect_status 308 https://console.k8s.internal.egon.top/hubble
        expect_status 401 https://console.k8s.internal.egon.top/hubble/
        [[ "$(curl "${curl_flags[@]}" --fail https://rancher.egon.top/ping)" == pong ]] || fail "Rancher /ping 未返回 pong。"
        echo "$mode：UDP/TCP DNS、系统解析、Leaf TLS 与三个面板入口通过。"
        if [[ "$mode" == vpn && $# == 3 ]]; then
            verify_nodeport_denial "$3"
        fi
        ;;
    public)
        [[ $# == 3 ]] || usage
        for path in /dashboard/ /dashboard/c/main/nodes /dashboard/clusters/main/api/v1/nodes /hubble/; do
            expect_status 403 "https://console.k8s.internal.egon.top$path" --resolve "console.k8s.internal.egon.top:443:$3" \
                -H 'X-Forwarded-User: root' -H 'X-Forwarded-For: 172.22.92.15'
        done
        expect_status 200 https://rancher.egon.top/ --resolve "rancher.egon.top:443:$3"
        expect_status 401 https://rancher.egon.top/v3/clusters --resolve "rancher.egon.top:443:$3"
        echo "公网 Headlamp 与 Hubble 被拒绝，Rancher 登录入口通过。"
        ;;
    worker)
        [[ $# == 3 ]] || usage
        ip -o -4 address show | grep -Eq ' inet 172\.22\.92\.(109|110)/24 ' || fail "本检查应从非管理 worker VM 执行。"
        for host in console.k8s.internal.egon.top rancher.egon.top; do
            expect_status 403 "https://$host/" --resolve "$host:443:$pve" \
                -H 'X-Forwarded-For: 172.22.92.15' -H 'X-Real-IP: 172.22.92.15'
        done
        echo "非管理 worker 无法经 HTTPS 反代访问面板。"
        verify_nodeport_denial "$3"
        ;;
    *)
        usage
        ;;
esac
