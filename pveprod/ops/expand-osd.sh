#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf '%s\n' 'Usage: expand-osd.sh --from-gib N --to-gib N [--dry-run] {inspect|rescan|expand} {0|1|2}
       expand-osd.sh --from-gib N --to-gib N --execute --confirm ACTION:osd.ID:FROM:TO {rescan|expand} {0|1|2}

--dry-run  Print the selected device, capacities and operation without reading the host.
inspect    Read the registered storage VM and BlueStore labels. Requires root on storage01-03.
rescan     Rescan the SCSI disk if needed, then resize the LVM physical volume.
expand     Stop the OSD, grow its LV and BlueStore, run fsck, and restart it.

The 120 to 180 and 180 to 210 GiB profiles use the same registered OSD identities.
Run live operations as root on the matching storage VM through admin, one OSD at a time.
Before rescan or expand, verify Ceph health, the scoped noout flag, and the PVE disk
resize in the maintenance window. The confirmation binds the action, OSD and capacities.
Example confirmation for expand 0 from 180 to 210 GiB: expand:osd.0:180:210.'
}

invalid() {
  printf 'expand-osd: %s\nSee --help.\n' "$1" >&2
  exit 2
}

require_equal() {
  if [[ "$1" != "$2" ]]; then
    printf 'expand-osd: %s (expected %s, got %s)\n' "$3" "$2" "$1" >&2
    exit 1
  fi
}

if (( $# == 0 )); then
  usage
  exit 0
fi

from_gib=
to_gib=
confirmation=
dry_run=0
execute=0
positional=()
positional_count=0
while (( $# )); do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --from-gib)
      [[ $# -ge 2 && -n "$2" && -z "$from_gib" ]] || invalid 'specify --from-gib once with a value'
      from_gib=$2
      shift ;;
    --to-gib)
      [[ $# -ge 2 && -n "$2" && -z "$to_gib" ]] || invalid 'specify --to-gib once with a value'
      to_gib=$2
      shift ;;
    --confirm)
      [[ $# -ge 2 && -n "$2" && -z "$confirmation" ]] || invalid 'specify --confirm once with a value'
      confirmation=$2
      shift ;;
    --dry-run)
      (( dry_run == 0 )) || invalid 'specify --dry-run once'
      dry_run=1 ;;
    --execute)
      (( execute == 0 )) || invalid 'specify --execute once'
      execute=1 ;;
    -*) invalid 'unknown option' ;;
    *) positional+=("$1"); positional_count=$(( positional_count + 1 )) ;;
  esac
  shift
done

(( positional_count == 2 )) || invalid 'choose exactly one action and one OSD'
action=${positional[0]}
osd=${positional[1]}
case "$action" in
  inspect|rescan|expand) ;;
  *) invalid 'action must be inspect, rescan or expand' ;;
esac

# Keep byte counts exact in both Bash arithmetic and jq's JSON number comparisons.
# The upper bound is floor((2^53 - 1) / 2^30).
[[ "$from_gib" =~ ^[1-9][0-9]{0,9}$ && "$to_gib" =~ ^[1-9][0-9]{0,9}$ ]] ||
  invalid 'capacities must be positive base-10 integers in GiB'
(( from_gib < to_gib && to_gib <= 8388607 )) ||
  invalid 'require 0 < from-gib < to-gib <= 8388607'

case "$osd" in
  0)
    node=storage01
    osd_uuid=6f86e4f7-33a3-48cb-b5b4-4309cb4289d7
    pv_uuid=URXle9-BpRI-DGB9-wNe3-lK3g-1GA0-JPapEk
    ;;
  1)
    node=storage02
    osd_uuid=eadbef02-df99-4888-a668-12b72a132a86
    pv_uuid=w7vdLo-BRfY-9FhA-iQO3-3pnH-7RHI-nmGegC
    ;;
  2)
    node=storage03
    osd_uuid=82e8d771-8786-46db-835f-6f390a00a20e
    pv_uuid=5dJQ5Z-JFeu-RQ9T-Htny-CNI5-Z0C7-ufDQ6Y
    ;;
  *) invalid 'OSD ID must be 0, 1 or 2' ;;
esac

fsid=15168de2-e8b0-11f1-ad19-bc2411da042e
by_id=/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1
unit="ceph-$fsid@osd.$osd.service"
store="/var/lib/ceph/osd/ceph-$osd"
gib=$(( 1024 ** 3 ))
disk_block_offset=$(( 4 * 1024 ** 2 ))
prior_disk=$(( from_gib * gib ))
target_disk=$(( to_gib * gib ))
prior_block=$(( prior_disk - disk_block_offset ))
target_block=$(( target_disk - disk_block_offset ))
required_free=$(( target_disk - prior_disk ))

confirm_token="$action:osd.$osd:$from_gib:$to_gib"
if (( dry_run )); then
  (( execute == 0 )) && [[ -z "$confirmation" ]] || invalid '--dry-run cannot be combined with --execute or --confirm'
  printf 'DRY RUN: %s osd.%s on %s (%s -> %s GiB)\n' "$action" "$osd" "$node" "$from_gib" "$to_gib"
  printf 'FSID=%s OSD_UUID=%s PV_UUID=%s device=%s unit=%s\n' "$fsid" "$osd_uuid" "$pv_uuid" "$by_id" "$unit"
  printf 'disk_bytes=%s -> %s block_bytes=%s -> %s expected_free_bytes=%s\n' \
    "$prior_disk" "$target_disk" "$prior_block" "$target_block" "$required_free"
  if [[ "$action" != inspect ]]; then
    printf 'Live operation requires --execute --confirm %s and the external Ceph health/noout checks.\n' "$confirm_token"
  fi
  exit 0
fi

if [[ "$action" == inspect ]]; then
  (( execute == 0 )) && [[ -z "$confirmation" ]] || invalid 'inspect does not accept --execute or --confirm'
else
  (( execute == 1 )) && [[ "$confirmation" == "$confirm_token" ]] ||
    invalid "live $action requires --execute --confirm $confirm_token"
fi

actual=$(id -u)
require_equal "$actual" 0 'run as root on the selected storage VM'
actual=$(hostname -s)
require_equal "$actual" "$node" 'OSD-to-host mapping differs'
actual=$(pvs --noheadings -o pv_uuid "$by_id" | xargs)
require_equal "$actual" "$pv_uuid" 'PV UUID differs'
vg=$(pvs --noheadings -o vg_name "$by_id" | xargs)
[[ -n "$vg" ]] || invalid 'registered PV has no volume group'
lv=$(readlink "/var/lib/ceph/$fsid/osd.$osd/block")
require_equal "$lv" "/dev/$vg/osd-block-$osd_uuid" 'FSID/OSD block link differs'
actual=$(vgs --noheadings -o pv_count "$vg" | xargs)
require_equal "$actual" 1 'expected exactly one PV in the VG'
actual=$(vgs --noheadings -o lv_count "$vg" | xargs)
require_equal "$actual" 1 'expected exactly one LV in the VG'

bluestore() {
  cephadm shell --fsid "$fsid" --name "osd.$osd" -- ceph-bluestore-tool "$@" </dev/null
}

verify_labels() {
  bluestore show-label --dev "$store/block" |
    jq -e --argjson size "$1" --arg uuid "$osd_uuid" '
      [to_entries[].value] |
      length >= 1 and all(.[]; .size == $size and .osd_uuid == $uuid and .description == "main")
    ' >/dev/null
}

require_free_space() {
  local actual
  actual=$(pvs --noheadings --units b --nosuffix -o pv_free "$by_id" | xargs)
  require_equal "$actual" "$required_free" 'PV free bytes differ from requested growth'
}

disk=$(blockdev --getsize64 "$by_id")
block=$(blockdev --getsize64 "$lv")
printf '%s osd.%s %s disk=%s block=%s unit=%s boot=%s\n' \
  "$node" "$osd" "$action" "$disk" "$block" \
  "$(systemctl is-active "$unit" || true)" "$(cat /proc/sys/kernel/random/boot_id)"

case "$action" in
  inspect)
    [[ "$block" == "$prior_block" || "$block" == "$target_block" ]] ||
      require_equal "$block" "$prior_block or $target_block" 'unexpected LV size'
    verify_labels "$block"
    ;;
  rescan)
    systemctl is-active --quiet "$unit"
    block=$(blockdev --getsize64 "$lv")
    require_equal "$block" "$prior_block" 'LV must be at its prior size before rescan'
    disk=$(blockdev --getsize64 "$by_id")
    if [[ "$disk" == "$prior_disk" ]]; then
      kname=$(lsblk -dn -o KNAME "$by_id")
      [[ "$kname" =~ ^sd[a-z]+$ ]] || invalid 'registered disk does not map to a SCSI sd device'
      printf '1\n' | tee "/sys/class/block/$kname/device/rescan" >/dev/null
    fi
    disk=$(blockdev --getsize64 "$by_id")
    block=$(blockdev --getsize64 "$lv")
    require_equal "$disk" "$target_disk" 'rescan did not expose the target disk capacity'
    require_equal "$block" "$prior_block" 'LV must remain at its prior size after rescan'
    pvresize "$by_id"
    require_free_space
    ;;
  expand)
    disk=$(blockdev --getsize64 "$by_id")
    block=$(blockdev --getsize64 "$lv")
    require_equal "$disk" "$target_disk" 'disk does not have the target capacity'
    require_equal "$block" "$prior_block" 'LV must be at its prior size before expansion'
    require_free_space
    systemctl is-active --quiet "$unit"
    systemctl is-enabled --quiet "$unit"
    verify_labels "$prior_block"
    recovery() {
      result=$?
      if (( result != 0 )); then
        if [[ "$(blockdev --getsize64 "$lv")" == "$prior_block" ]]; then
          systemctl start "$unit" || printf 'Automatic restart failed for %s. Inspect systemd before retrying.\n' "$unit" >&2
        else
          printf 'Stopped after possible LV growth. Verify BlueStore expansion and fsck before restarting %s.\n' "$unit" >&2
        fi
      fi
      exit "$result"
    }
    trap recovery EXIT
    printf 'osd.%s stop began %s\n' "$osd" "$(date -u +%FT%TZ)"
    systemctl stop "$unit"
    require_equal "$(systemctl is-active "$unit" || true)" inactive 'OSD failed to stop cleanly'
    lvextend -l +100%FREE "$lv" "$by_id"
    block=$(blockdev --getsize64 "$lv")
    require_equal "$block" "$target_block" 'LV growth did not reach the target size'
    bluestore bluefs-bdev-expand --path "$store"
    verify_labels "$target_block"
    bluestore fsck --path "$store"
    systemctl start "$unit"
    trap - EXIT
    systemctl is-active --quiet "$unit"
    printf 'osd.%s systemd active %s\n' "$osd" "$(date -u +%FT%TZ)"
    ;;
esac
