#!/usr/bin/env bash
set -euo pipefail

# The original 180-to-210 GiB asset moved here from the database recovery evidence.
# This entry retains its fixed profile and requires the unified maintenance gates.
script_path=${BASH_SOURCE[0]}
script_dir=${script_path%/*}
if [[ "$script_dir" == "$script_path" ]]; then
  script_dir=.
fi
usage() {
  printf '%s\n' 'Usage: expand-osd-180-to-210.sh [--dry-run] {inspect|rescan|expand} {0|1|2}
       expand-osd-180-to-210.sh --execute --confirm ACTION:osd.ID:180:210 {rescan|expand} {0|1|2}

Fixed 180 to 210 GiB profile. Run live operations as root on the matching storage VM.
For the storage and maintenance requirements, see expand-osd.sh --help.'
}
if (( $# == 0 )); then
  usage
  exit 0
fi
for argument in "$@"; do
  if [[ "$argument" == --help || "$argument" == -h ]]; then
    usage
    exit 0
  fi
done
exec "$BASH" "$script_dir/expand-osd.sh" --from-gib 180 --to-gib 210 "$@"
