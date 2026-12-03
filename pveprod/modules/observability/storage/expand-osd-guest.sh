#!/usr/bin/env bash
set -euo pipefail

# Run as root on the selected storage VM through admin, one OSD at a time.
# The operator owns the external Ceph health gates and scoped noout flag.
action=${1:?inspect, rescan or expand required}
osd=${2:?OSD ID required}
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
  *) exit 2 ;;
esac

fsid=15168de2-e8b0-11f1-ad19-bc2411da042e
by_id=/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1
unit="ceph-$fsid@osd.$osd.service"
store="/var/lib/ceph/osd/ceph-$osd"
prior_disk=128849018880
target_disk=193273528320
prior_block=128844824576
target_block=193269334016

test "$(id -u)" = 0
test "$(hostname -s)" = "$node"
test "$(pvs --noheadings -o pv_uuid "$by_id" | xargs)" = "$pv_uuid"
vg=$(pvs --noheadings -o vg_name "$by_id" | xargs)
lv=$(readlink "/var/lib/ceph/$fsid/osd.$osd/block")
test "$lv" = "/dev/$vg/osd-block-$osd_uuid"
test "$(vgs --noheadings -o pv_count "$vg" | xargs)" = 1
test "$(vgs --noheadings -o lv_count "$vg" | xargs)" = 1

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

printf '%s osd.%s %s disk=%s block=%s unit=%s boot=%s\n' \
  "$node" "$osd" "$action" "$(blockdev --getsize64 "$by_id")" "$(blockdev --getsize64 "$lv")" \
  "$(systemctl is-active "$unit" || true)" "$(cat /proc/sys/kernel/random/boot_id)"

case "$action" in
  inspect)
    block=$(blockdev --getsize64 "$lv")
    test "$block" = "$prior_block" || test "$block" = "$target_block"
    verify_labels "$block"
    ;;
  rescan)
    systemctl is-active --quiet "$unit"
    if test "$(blockdev --getsize64 "$by_id")" = "$prior_disk"; then
      kname=$(lsblk -dn -o KNAME "$by_id")
      [[ "$kname" =~ ^sd[a-z]+$ ]]
      printf '1\n' > "/sys/class/block/$kname/device/rescan"
    fi
    test "$(blockdev --getsize64 "$by_id")" = "$target_disk"
    test "$(blockdev --getsize64 "$lv")" = "$prior_block"
    pvresize "$by_id"
    test "$(pvs --noheadings --units b --nosuffix -o pv_free "$by_id" | xargs)" = 64424509440
    ;;
  expand)
    test "$(blockdev --getsize64 "$by_id")" = "$target_disk"
    test "$(blockdev --getsize64 "$lv")" = "$prior_block"
    test "$(pvs --noheadings --units b --nosuffix -o pv_free "$by_id" | xargs)" = 64424509440
    systemctl is-active --quiet "$unit"
    systemctl is-enabled --quiet "$unit"
    verify_labels "$prior_block"
    recovery() {
      result=$?
      if (( result != 0 )); then
        if test "$(blockdev --getsize64 "$lv")" = "$prior_block"; then
          systemctl start "$unit"
        else
          printf 'Stopped after LV growth. Verify BlueStore expansion and fsck before restarting %s.\n' "$unit" >&2
        fi
      fi
      exit "$result"
    }
    trap recovery EXIT
    printf 'osd.%s stop began %s\n' "$osd" "$(date -u +%FT%TZ)"
    systemctl stop "$unit"
    test "$(systemctl is-active "$unit" || true)" = inactive
    lvextend -l +100%FREE "$lv" "$by_id"
    test "$(blockdev --getsize64 "$lv")" = "$target_block"
    bluestore bluefs-bdev-expand --path "$store"
    verify_labels "$target_block"
    bluestore fsck --path "$store"
    systemctl start "$unit"
    trap - EXIT
    systemctl is-active --quiet "$unit"
    printf 'osd.%s systemd active %s\n' "$osd" "$(date -u +%FT%TZ)"
    ;;
  *) exit 2 ;;
esac
