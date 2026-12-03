#!/usr/bin/env bash
# 在 ProdPVE92 宿主机按批次克隆并预检十台 Kubernetes VM（07-01）。
# 规格与 pveprod/inventory/vms.yaml 保持一致（由 check-inventory.py 交叉校验）。
#
# 用法示例（在 ProdPVE92 Shell 以 root 执行）：
#   bash provision-k8s-vms.sh --action preflight --batch all
#   bash provision-k8s-vms.sh --action clone --batch cp --dry-run
#   bash provision-k8s-vms.sh --action clone --batch cp
#   bash provision-k8s-vms.sh --action clone --batch infra
#   bash provision-k8s-vms.sh --action clone --batch storage
#   bash provision-k8s-vms.sh --action clone --batch worker
#   bash provision-k8s-vms.sh --action hostkeys --batch all
#   bash provision-k8s-vms.sh --action post-verify --batch all
#   bash provision-k8s-vms.sh --action mark-done --batch all
set -euo pipefail

# 格式: "batch vmid hostname vcpu ram_gib disk_gib osd_gib ip"
VM_SPECS=(
  "cp 1001 cp01 4 8 32 0 172.22.92.101"
  "cp 1002 cp02 4 8 32 0 172.22.92.102"
  "cp 1003 cp03 4 8 32 0 172.22.92.103"
  "infra 1004 infra01 8 12 32 0 172.22.92.104"
  "infra 1005 infra02 8 12 32 0 172.22.92.105"
  "storage 1006 storage01 8 24 32 180 172.22.92.106"
  "storage 1007 storage02 8 24 32 180 172.22.92.107"
  "storage 1008 storage03 8 24 32 180 172.22.92.108"
  "worker 1009 worker01 8 16 32 0 172.22.92.109"
  "worker 1010 worker02 8 16 32 0 172.22.92.110"
)

ACTION=""
BATCH=""
HOSTS_CSV=""
DRY_RUN=false
SKIP_START=false
DNS_OVERRIDE=""
ENV_FILE="${CNPL_PVE_ENV:-/root/cnpl-pve9/env.sh}"

usage() {
  cat <<'USAGE'
用法:
  provision-k8s-vms.sh --action <preflight|clone|hostkeys|post-verify|mark-done>
                       (--batch <cp|infra|storage|worker|all> | --hosts <host1,host2,...>)
                       [--dns <ipv4>] [--skip-start] [--dry-run]

动作说明:
  preflight     只读检查模板、部署公钥、Harbor/Nexus、宿主机资源及目标 VMID
  clone         按批从模板 9000 克隆并配置十台节点（storage 按 VM 台账附加原始 OSD 盘），启动并采集指纹
  hostkeys      对已运行节点重新采集 MAC、SMBIOS UUID 与 SSH ED25519 指纹
  post-verify   在 base.yml 完成后检查 Guest Agent、主机名及 PVE 宿主余量（free/pvesm/lvs）
  mark-done     确认 Guest Agent 可达后，从 /root/cnpl-pve9/remaining-vms.txt 移出已完成行
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --action)
      ACTION="${2:?缺少 --action 参数}"
      shift 2
      ;;
    --batch)
      BATCH="${2:?缺少 --batch 参数}"
      shift 2
      ;;
    --hosts)
      HOSTS_CSV="${2:?缺少 --hosts 参数}"
      shift 2
      ;;
    --dns)
      DNS_OVERRIDE="${2:?缺少 --dns 参数}"
      shift 2
      ;;
    --skip-start)
      SKIP_START=true
      shift
      ;;
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: 未知参数: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -z "$ACTION" ]]; then
  echo "ERROR: 必须指定 --action" >&2
  usage >&2
  exit 2
fi

if [[ -z "$BATCH" && -z "$HOSTS_CSV" ]]; then
  echo "ERROR: 必须指定 --batch 或 --hosts" >&2
  usage >&2
  exit 2
fi

if [[ -n "$BATCH" && -n "$HOSTS_CSV" ]]; then
  echo "ERROR: --batch 与 --hosts 不能同时指定" >&2
  exit 2
fi

SELECTED_SPECS=()
select_targets() {
  local line b id name rest
  if [[ -n "$BATCH" ]]; then
    case "$BATCH" in
      cp|infra|storage|worker|all) ;;
      *)
        echo "ERROR: 无效的 --batch 值 '$BATCH'（允许: cp, infra, storage, worker, all）" >&2
        exit 2
        ;;
    esac
    for line in "${VM_SPECS[@]}"; do
      read -r b _ <<<"$line"
      if [[ "$BATCH" == "all" || "$b" == "$BATCH" ]]; then
        SELECTED_SPECS+=("$line")
      fi
    done
  else
    local IFS=','
    read -ra wanted <<<"$HOSTS_CSV"
    local h found
    for h in "${wanted[@]}"; do
      found=false
      for line in "${VM_SPECS[@]}"; do
        read -r _ _ name _ <<<"$line"
        if [[ "$name" == "$h" ]]; then
          SELECTED_SPECS+=("$line")
          found=true
          break
        fi
      done
      if [[ "$found" == false ]]; then
        echo "ERROR: 未知主机名 '$h'（仅支持 cp01-03, infra01-02, storage01-03, worker01-02）" >&2
        exit 2
      fi
    done
  fi
}

require_pve_env() {
  if ! command -v qm >/dev/null 2>&1 || ! command -v pvesh >/dev/null 2>&1; then
    echo "ERROR: 未检测到 qm/pvesh，请在 ProdPVE92 宿主机以 root 运行此脚本。" >&2
    exit 1
  fi
  if [[ ! -f "$ENV_FILE" ]]; then
    echo "ERROR: 未找到环境参数文件 $ENV_FILE" >&2
    exit 1
  fi
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  : "${STORE:?env.sh 缺少 STORE}"
  : "${TEMPLATE:?env.sh 缺少 TEMPLATE}"
  : "${GATEWAY:?env.sh 缺少 GATEWAY}"
  : "${PREFIX:?env.sh 缺少 PREFIX}"
  : "${WORK:?env.sh 缺少 WORK}"

  DEPLOY_PUB="${WORK}/deploy.pub"
  if [[ ! -f "$DEPLOY_PUB" ]]; then
    echo "ERROR: 未找到部署公钥 $DEPLOY_PUB" >&2
    exit 1
  fi
  ssh-keygen -l -f "$DEPLOY_PUB" >/dev/null
  DNS_SERVER="${DNS_OVERRIDE:-${INTERNAL_DNS:-172.22.92.11}}"
  KNOWN_HOSTS_OUT="${WORK}/k8s-known_hosts.batch"
  REMAINING_FILE="${WORK}/remaining-vms.txt"
}

run_cmd() {
  if [[ "$DRY_RUN" == true ]]; then
    printf '[DRY-RUN] %s\n' "$*"
  else
    "$@"
  fi
}

do_preflight() {
  echo "=== [1/4] 模板与部署公钥检查 ==="
  echo "STORE=$STORE TEMPLATE=$TEMPLATE GATEWAY=$GATEWAY PREFIX=$PREFIX DNS_SERVER=$DNS_SERVER"
  echo "DEPLOY_PUB: $(ssh-keygen -lf "$DEPLOY_PUB")"
  if ! qm config "$TEMPLATE" | grep -q '^template: 1'; then
    echo "ERROR: VMID $TEMPLATE 不是模板（缺少 template: 1）" >&2
    exit 1
  fi
  local tpl_status
  tpl_status="$(qm status "$TEMPLATE" | awk '{print $2}')"
  if [[ "$tpl_status" != "stopped" ]]; then
    echo "ERROR: 模板 $TEMPLATE 当前状态为 '$tpl_status'，必须为 stopped" >&2
    exit 1
  fi
  echo "Template $TEMPLATE OK (stopped, template=1)"

  echo "=== [2/4] 阶段 05–06 制品服务检查 ==="
  local ca=/etc/nginx/tls/cnpl-lab-root-ca.crt
  local harbor=harbor.k8s.internal.egon.top nexus=nexus.svc.internal.egon.top
  curl --fail --silent --show-error --noproxy '*' --max-time 15 --cacert "$ca" \
    --resolve "$harbor:443:172.22.92.12" "https://$harbor/api/v2.0/health" |
    python3 -c 'import json, sys; sys.exit(json.load(sys.stdin).get("status") != "healthy")'
  curl --fail --silent --show-error --noproxy '*' --max-time 15 --cacert "$ca" \
    --resolve "$nexus:443:172.22.92.14" "https://$nexus/service/rest/v1/status" >/dev/null
  echo "Harbor 与 Nexus 内部 HTTPS 可用"

  echo "=== [3/4] 宿主机内存与存储余量 ==="
  free -h
  pvesm status
  lvs -o lv_name,vg_name,lv_size,data_percent,metadata_percent

  echo "=== [4/4] 目标 VMID 状态核对 ==="
  PREFLIGHT_EXISTING=0
  local line b id name cores ram disk osd ip
  for line in "${SELECTED_SPECS[@]}"; do
    read -r b id name cores ram disk osd ip <<<"$line"
    if qm status "$id" >/dev/null 2>&1; then
      echo "  [EXISTS] $id $name ($ip) -> $(qm status "$id")"
      PREFLIGHT_EXISTING=$((PREFLIGHT_EXISTING + 1))
    else
      pvesh get /cluster/nextid --vmid "$id" >/dev/null
      echo "  [FREE]   $id $name ($ip) ${cores}C/${ram}G/sys=${disk}G/osd=${osd}G"
    fi
  done
}

upsert_known_host() {
  local key_line="$1" ip="$2"
  touch "$KNOWN_HOSTS_OUT"
  chmod 0644 "$KNOWN_HOSTS_OUT"
  local tmp
  tmp="$(mktemp)"
  grep -v -F "${ip} " "$KNOWN_HOSTS_OUT" >"$tmp" || true
  printf '%s\n' "$key_line" >>"$tmp"
  mv "$tmp" "$KNOWN_HOSTS_OUT"
}

collect_vm_identity() {
  local id="$1" name="$2" ip="$3"
  local cfg mac uuid key_line fp=""
  cfg="$(qm config "$id")"
  mac="$(printf '%s\n' "$cfg" | sed -n 's/^net0: [^=]*=\([^,]*\).*/\1/p')"
  uuid="$(printf '%s\n' "$cfg" | sed -n 's/^smbios1: uuid=\([^,]*\).*/\1/p')"

  local attempt=0
  key_line=""
  while [[ $attempt -lt 24 ]]; do
    key_line="$(ssh-keyscan -T 5 -t ed25519 "$ip" 2>/dev/null | grep -E "^${ip} ssh-ed25519 " | head -n1 || true)"
    if [[ -n "$key_line" ]]; then
      break
    fi
    attempt=$((attempt + 1))
    sleep 5
  done

  if [[ -z "$key_line" ]]; then
    echo "ERROR: 等待 $name ($ip) SSH ED25519 端口超时（120s），请用 qm terminal $id 排查。" >&2
    return 1
  fi

  local tmpkey
  tmpkey="$(mktemp)"
  printf '%s\n' "$key_line" >"$tmpkey"
  fp="$(ssh-keygen -lf "$tmpkey")"
  rm -f "$tmpkey"

  upsert_known_host "$key_line" "$ip"
  printf 'IDENTITY %s (%s): ip=%s mac=%s uuid=%s fp=%s\n' "$id" "$name" "$ip" "$mac" "$uuid" "$fp"
}

do_clone() {
  do_preflight
  if [[ "$PREFLIGHT_EXISTING" -gt 0 ]]; then
    if [[ "$DRY_RUN" == true ]]; then
      echo "WARN: 有 $PREFLIGHT_EXISTING 个目标 VMID 已存在；dry-run 仅打印其余未创建节点命令。" >&2
    else
      echo "ERROR: 检测到 $PREFLIGHT_EXISTING 个目标 VMID 已存在，中止克隆（请改用 --hosts 仅指定未创建节点，避免覆盖现有机器）。" >&2
      exit 1
    fi
  fi

  echo "=== 开始克隆并初始化配置 ==="
  local line b id name cores ram disk osd ip
  for line in "${SELECTED_SPECS[@]}"; do
    read -r b id name cores ram disk osd ip <<<"$line"
    if qm status "$id" >/dev/null 2>&1; then
      echo "[SKIP-EXISTS] $id $name 已存在"
      continue
    fi
    echo "--- 处理 $id $name ($b: ${cores}C / ${ram}GiB / sys ${disk}GiB / osd ${osd}GiB / $ip) ---"
    run_cmd qm clone "$TEMPLATE" "$id" --full 1 --storage "$STORE" --name "$name"
    run_cmd qm set "$id" \
      --cores "$cores" \
      --memory "$((ram * 1024))" \
      --balloon 0 \
      --ciuser ops \
      --sshkeys "$DEPLOY_PUB" \
      --nameserver "$DNS_SERVER" \
      --ipconfig0 "ip=$ip/$PREFIX,gw=$GATEWAY"
    run_cmd qm disk resize "$id" scsi0 "${disk}G"
    if [[ "$osd" -gt 0 ]]; then
      run_cmd qm set "$id" --scsi1 "$STORE:${osd},discard=on,iothread=1,ssd=1"
    fi
    run_cmd qm cloudinit update "$id"
    if [[ "$SKIP_START" == false ]]; then
      run_cmd qm start "$id"
      if [[ "$DRY_RUN" == false ]]; then
        collect_vm_identity "$id" "$name" "$ip"
      fi
    fi
  done

  if [[ "$DRY_RUN" == false && "$SKIP_START" == false ]]; then
    echo "=== 指纹清单已写入 $KNOWN_HOSTS_OUT ==="
    echo "核对无误后可在 admin (/home/ops/.ssh/known_hosts) 导入，并运行 base.yml 与 verify-07-01.yml。"
  fi
}

do_hostkeys() {
  local line b id name cores ram disk osd ip
  for line in "${SELECTED_SPECS[@]}"; do
    read -r b id name cores ram disk osd ip <<<"$line"
    if [[ "$DRY_RUN" == true ]]; then
      echo "[DRY-RUN] collect_vm_identity $id $name $ip"
    else
      collect_vm_identity "$id" "$name" "$ip"
    fi
  done
  if [[ "$DRY_RUN" == false ]]; then
    echo "=== 指纹清单已更新: $KNOWN_HOSTS_OUT ==="
  fi
}

do_post_verify() {
  local line b id name cores ram disk osd ip ga_host
  for line in "${SELECTED_SPECS[@]}"; do
    read -r b id name cores ram disk osd ip <<<"$line"
    if [[ "$DRY_RUN" == true ]]; then
      echo "[DRY-RUN] qm status $id && qm agent $id ping && qm agent $id get-host-name"
      continue
    fi
    local st
    st="$(qm status "$id" | awk '{print $2}')"
    if [[ "$st" != "running" ]]; then
      echo "ERROR: $id ($name) 状态为 '$st'，预期 running" >&2
      exit 1
    fi
    qm agent "$id" ping
    ga_host="$(qm agent "$id" get-host-name | sed -n 's/.*"host-name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
    if [[ "$ga_host" != "$name" ]]; then
      echo "ERROR: $id Guest Agent 主机名为 '$ga_host'，预期 '$name'" >&2
      exit 1
    fi
    echo "[OK] $id $name: running, guest-agent OK, host-name=$ga_host"
  done
  echo "=== ProdPVE92 资源余量 ==="
  free -h
  pvesm status
  lvs -o lv_name,vg_name,lv_size,data_percent,metadata_percent
}

do_mark_done() {
  if [[ ! -f "$REMAINING_FILE" ]]; then
    echo "INFO: $REMAINING_FILE 不存在，无需清理。"
    return 0
  fi
  local bak="${REMAINING_FILE}.bak.$(date +%Y%m%d%H%M%S)"
  if [[ "$DRY_RUN" == false ]]; then
    cp -a "$REMAINING_FILE" "$bak"
    echo "已备份 $REMAINING_FILE -> $bak"
  fi
  local line b id name cores ram disk osd ip
  for line in "${SELECTED_SPECS[@]}"; do
    read -r b id name cores ram disk osd ip <<<"$line"
    if [[ "$DRY_RUN" == true ]]; then
      echo "[DRY-RUN] check qm agent $id ping && remove '^$id ' from $REMAINING_FILE"
      continue
    fi
    qm agent "$id" ping
    local tmp
    tmp="$(mktemp)"
    grep -v -E "^${id}[[:space:]]" "$REMAINING_FILE" >"$tmp" || true
    mv "$tmp" "$REMAINING_FILE"
    echo "已从 $REMAINING_FILE 移出: $id $name"
  done
  if [[ "$DRY_RUN" == false ]]; then
    echo "=== $REMAINING_FILE 剩余内容 ==="
    cat "$REMAINING_FILE" || true
  fi
}

select_targets
require_pve_env

case "$ACTION" in
  preflight)
    do_preflight
    ;;
  clone)
    do_clone
    ;;
  hostkeys)
    do_hostkeys
    ;;
  post-verify)
    do_post_verify
    ;;
  mark-done)
    do_mark_done
    ;;
  *)
    echo "ERROR: 未知 --action '$ACTION'" >&2
    usage >&2
    exit 2
    ;;
esac
