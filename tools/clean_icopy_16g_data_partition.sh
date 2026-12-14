#!/usr/bin/env bash
set -euo pipefail

# Clean bulky backup/desktop-metadata files from the iCopy-X 16G source card's
# p4 data partition. This is intended before cloning the 16G card to a larger
# card, so stale backups are not copied again.
#
# Default device observed on 2026-05-05:
#   16G source card: /dev/disk6
#
# Dry run:
#   sudo bash tools/clean_icopy_16g_data_partition.sh --dry-run
#
# Apply:
#   sudo bash tools/clean_icopy_16g_data_partition.sh --apply
#
# If disk numbers changed:
#   sudo env DISK=/dev/disk6 bash tools/clean_icopy_16g_data_partition.sh --apply

DISK="${DISK:-/dev/disk6}"
MODE="${1:---dry-run}"

EXPECTED_P4_START=7802880
EXPECTED_P4_SIZE=23146496

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

run() {
  printf '+'
  printf ' %q' "$@"
  printf '\n'
  "$@"
}

raw_disk() {
  case "$1" in
    /dev/rdisk*) printf '%s\n' "$1" ;;
    /dev/disk*) printf '/dev/r%s\n' "${1#/dev/}" ;;
    *) die "unexpected disk path: $1" ;;
  esac
}

part_dev() {
  printf '%ss%s\n' "$1" "$2"
}

plist_value() {
  local dev="$1"
  local key="$2"
  diskutil info -plist "$dev" | plutil -extract "$key" raw -o - - 2>/dev/null
}

disk_bytes() {
  plist_value "$1" Size
}

part_offset_sectors() {
  local bytes
  bytes="$(plist_value "$1" PartitionMapPartitionOffset)"
  printf '%d\n' $((bytes / 512))
}

part_size_sectors() {
  local bytes
  bytes="$(plist_value "$1" Size)"
  printf '%d\n' $((bytes / 512))
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "missing command: $1"
}

cleanup_mount() {
  set +e
  if [[ -n "${MNT:-}" && -d "$MNT" ]]; then
    diskutil unmount "$MNT" >/dev/null 2>&1 || umount "$MNT" >/dev/null 2>&1
    rmdir "$MNT" >/dev/null 2>&1
  fi
}

usage() {
  cat <<EOF
Usage:
  sudo bash tools/clean_icopy_16g_data_partition.sh --dry-run
  sudo bash tools/clean_icopy_16g_data_partition.sh --apply

Optional:
  DISK=/dev/disk6      Source 16G card disk.
  CLEAN_DUCKY=1        Also remove /ducky_storage_backups.
EOF
}

case "$MODE" in
  --dry-run) APPLY=0 ;;
  --apply) APPLY=1 ;;
  -h|--help) usage; exit 0 ;;
  *) usage; die "unknown mode: $MODE" ;;
esac

[[ "$(id -u)" -eq 0 ]] || die "run with sudo"
[[ -e "$DISK" ]] || die "disk not found: $DISK"

require_cmd diskutil
require_cmd plutil
require_cmd mount_msdos
require_cmd fsck_msdos
require_cmd du
require_cmd find

diskutil info "$DISK" | grep -q 'Device Location:.*External' ||
  die "$DISK is not reported as an external disk"

DISK_BYTES="$(disk_bytes "$DISK")"
DISK_SECTORS=$((DISK_BYTES / 512))
[[ "$DISK_SECTORS" -ge 30000000 && "$DISK_SECTORS" -le 33000000 ]] ||
  die "$DISK does not look like a 16G card: $DISK_SECTORS sectors"

P4="$(part_dev "$DISK" 4)"
RAW_P4="$(raw_disk "$P4")"
[[ -e "$P4" ]] || die "p4 not found: $P4"
[[ "$(part_offset_sectors "$P4")" -eq "$EXPECTED_P4_START" ]] ||
  die "$P4 start does not match expected 16G iCopy-X layout"
[[ "$(part_size_sectors "$P4")" -eq "$EXPECTED_P4_SIZE" ]] ||
  die "$P4 size does not match expected 16G iCopy-X layout"

cat <<EOF

Target data partition:
  $P4 on $DISK

Mode:
  $MODE

Default cleanup candidates:
  /backups/rootfs
  /backups/boot_rescue
  macOS/Windows desktop metadata:
    ._* files, .DS_Store, .Spotlight-V100, .Trashes, .fseventsd,
    .TemporaryItems, System Volume Information

Kept by default:
  dump files, lua scripts, firmware/client resources, wifi.conf,
  ducky payloads and ducky storage backups.

EOF

if [[ "${CLEAN_DUCKY:-0}" == "1" ]]; then
  printf 'Extra cleanup enabled: /ducky_storage_backups\n\n'
fi

run fsck_msdos -n "$RAW_P4" || true

MNT="$(mktemp -d /tmp/icopy_clean_p4.XXXXXX)"
trap cleanup_mount EXIT
run mount_msdos -o nobrowse,noowners "$P4" "$MNT"

printf '\nCurrent space:\n'
run df -h "$MNT"

printf '\nTop-level usage:\n'
find "$MNT" -mindepth 1 -maxdepth 1 -print0 |
  xargs -0 du -sh 2>/dev/null |
  sort -h || true

declare -a CANDIDATES=(
  "$MNT/backups/rootfs"
  "$MNT/backups/boot_rescue"
  "$MNT/.Spotlight-V100"
  "$MNT/.Trashes"
  "$MNT/.fseventsd"
  "$MNT/.TemporaryItems"
  "$MNT/System Volume Information"
)

if [[ "${CLEAN_DUCKY:-0}" == "1" ]]; then
  CANDIDATES+=("$MNT/ducky_storage_backups")
fi

printf '\nCleanup candidates found:\n'
FOUND=0
for path in "${CANDIDATES[@]}"; do
  if [[ -e "$path" ]]; then
    FOUND=1
    du -sh "$path" 2>/dev/null || true
  fi
done
APPLEDOUBLE_COUNT="$(
  {
    find "$MNT" \( -name '._*' -o -name '.DS_Store' \) -print 2>/dev/null || true
  } | wc -l | tr -d ' '
)"
printf 'AppleDouble/.DS_Store files: %s\n' "$APPLEDOUBLE_COUNT"

if [[ "$FOUND" -eq 0 && "$APPLEDOUBLE_COUNT" == "0" ]]; then
  printf '\nNothing obvious to clean.\n'
  exit 0
fi

if [[ "$APPLY" -eq 0 ]]; then
  cat <<EOF

Dry run only. Nothing was deleted.

To delete the candidates above:
  sudo env DISK=$DISK bash tools/clean_icopy_16g_data_partition.sh --apply

To also delete ducky_storage_backups:
  sudo env DISK=$DISK CLEAN_DUCKY=1 bash tools/clean_icopy_16g_data_partition.sh --apply

EOF
  exit 0
fi

DISK_NAME="$(basename "$DISK")"
printf '\nType "CLEAN %s" to delete the candidates above from %s: ' "$DISK_NAME" "$P4"
read -r CONFIRM
[[ "$CONFIRM" == "CLEAN $DISK_NAME" ]] || die "cancelled"

printf '\nDeleting cleanup candidates...\n'
for path in "${CANDIDATES[@]}"; do
  if [[ -e "$path" ]]; then
    run rm -rf "$path"
  fi
done

printf '\nDeleting AppleDouble/.DS_Store metadata...\n'
find "$MNT" \( -name '._*' -o -name '.DS_Store' \) -exec rm -f {} + 2>/dev/null || true

run sync

printf '\nSpace after cleanup:\n'
run df -h "$MNT"

run diskutil unmount "$MNT"
MNT=""
run fsck_msdos -fy "$RAW_P4"
run sync

printf '\nDone. Cleaned %s. You can now clone it to 128G.\n' "$P4"
