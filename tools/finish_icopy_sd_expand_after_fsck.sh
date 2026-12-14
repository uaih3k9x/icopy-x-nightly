#!/usr/bin/env bash
set -euo pipefail

# Continue tools/expand_icopy_sd_16_to_32.sh after it stopped at e2fsck on
# target userdata. This does not redo the 3810 MiB dd copy.

SRC_DISK="${SRC_DISK:-/dev/disk6}"
DST_DISK="${DST_DISK:-/dev/disk4}"

P2_START=131072
P2_SIZE=4458496
P3_START=4589568
P3_SIZE=8388608
P4_START=$((P3_START + P3_SIZE))

E2FSCK="${E2FSCK:-/opt/homebrew/opt/e2fsprogs/sbin/e2fsck}"
RESIZE2FS="${RESIZE2FS:-/opt/homebrew/opt/e2fsprogs/sbin/resize2fs}"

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

run_e2fsck() {
  local rc
  printf '+'
  printf ' %q' "$@"
  printf '\n'
  set +e
  "$@"
  rc=$?
  set -e
  if [[ "$rc" -eq 0 || "$rc" -eq 1 ]]; then
    return 0
  fi
  return "$rc"
}

part_dev() {
  printf '%ss%s\n' "$1" "$2"
}

raw_disk() {
  case "$1" in
    /dev/rdisk*) printf '%s\n' "$1" ;;
    /dev/disk*) printf '/dev/r%s\n' "${1#/dev/}" ;;
    *) die "unexpected disk path: $1" ;;
  esac
}

raw_part_dev() {
  raw_disk "$(part_dev "$1" "$2")"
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

verify_target_layout() {
  local dst_bytes dst_sectors p4_size
  dst_bytes="$(disk_bytes "$DST_DISK")"
  dst_sectors=$((dst_bytes / 512))
  p4_size=$((dst_sectors - P4_START))

  [[ "$(part_offset_sectors "$(part_dev "$DST_DISK" 2)")" -eq "$P2_START" ]] ||
    die "target p2 start mismatch"
  [[ "$(part_size_sectors "$(part_dev "$DST_DISK" 2)")" -eq "$P2_SIZE" ]] ||
    die "target p2 size mismatch"
  [[ "$(part_offset_sectors "$(part_dev "$DST_DISK" 3)")" -eq "$P3_START" ]] ||
    die "target p3 start mismatch"
  [[ "$(part_size_sectors "$(part_dev "$DST_DISK" 3)")" -eq "$P3_SIZE" ]] ||
    die "target p3 size mismatch"
  [[ "$(part_offset_sectors "$(part_dev "$DST_DISK" 4)")" -eq "$P4_START" ]] ||
    die "target p4 start mismatch"
  [[ "$(part_size_sectors "$(part_dev "$DST_DISK" 4)")" -eq "$p4_size" ]] ||
    die "target p4 size mismatch"
}

cleanup_mounts() {
  set +e
  if [[ -n "${SRC_P4_MNT:-}" && -d "$SRC_P4_MNT" ]]; then
    diskutil unmount "$SRC_P4_MNT" >/dev/null 2>&1 || umount "$SRC_P4_MNT" >/dev/null 2>&1
    rmdir "$SRC_P4_MNT" >/dev/null 2>&1
  fi
  if [[ -n "${DST_P4_MNT:-}" && -d "$DST_P4_MNT" ]]; then
    diskutil unmount "$DST_P4_MNT" >/dev/null 2>&1 || umount "$DST_P4_MNT" >/dev/null 2>&1
    rmdir "$DST_P4_MNT" >/dev/null 2>&1
  fi
}

trap cleanup_mounts EXIT

[[ "$(id -u)" -eq 0 ]] || die "run with sudo"
[[ -x "$E2FSCK" ]] || die "missing e2fsck at $E2FSCK"
[[ -x "$RESIZE2FS" ]] || die "missing resize2fs at $RESIZE2FS"
[[ "$SRC_DISK" != "$DST_DISK" ]] || die "source and target disk are the same"
[[ -e "$SRC_DISK" ]] || die "source disk not found: $SRC_DISK"
[[ -e "$DST_DISK" ]] || die "target disk not found: $DST_DISK"

cat <<EOF

This will continue the interrupted expansion.

Source, read-only:
  $SRC_DISK

Target, write:
  $DST_DISK

It will:
  1. resize/check target userdata p3
  2. recreate target p4 as FAT32 ICOPY-X
  3. copy source p4 files into target p4

EOF

diskutil list "$SRC_DISK"
diskutil list "$DST_DISK"

DST_NAME="$(basename "$DST_DISK")"
printf '\nType "FINISH %s" to continue: ' "$DST_NAME"
read -r CONFIRM
[[ "$CONFIRM" == "FINISH $DST_NAME" ]] || die "cancelled"

verify_target_layout

printf '\n[1/3] Finishing target p3 ext resize/check\n'
run diskutil unmountDisk force "$DST_DISK" || true
run_e2fsck "$E2FSCK" -f -y "$(part_dev "$DST_DISK" 3)"
run "$RESIZE2FS" "$(part_dev "$DST_DISK" 3)"
run_e2fsck "$E2FSCK" -f -y "$(part_dev "$DST_DISK" 3)"

printf '\n[2/3] Recreating target p4 as FAT32\n'
run diskutil unmountDisk force "$DST_DISK" || true
run newfs_msdos -F 32 -v ICOPY-X "$(raw_part_dev "$DST_DISK" 4)"

printf '\n[3/3] Copying ICOPY-X files from source p4 to target p4\n'
SRC_P4_MNT="$(mktemp -d /tmp/icopy_src_p4.XXXXXX)"
DST_P4_MNT="$(mktemp -d /tmp/icopy_dst_p4.XXXXXX)"
run mount_msdos -o rdonly,nobrowse "$(part_dev "$SRC_DISK" 4)" "$SRC_P4_MNT"
run mount_msdos -o nobrowse "$(part_dev "$DST_DISK" 4)" "$DST_P4_MNT"
run rsync -rt --progress --modify-window=2 "$SRC_P4_MNT"/ "$DST_P4_MNT"/
run sync
run diskutil unmount "$SRC_P4_MNT"
run diskutil unmount "$DST_P4_MNT"
rmdir "$SRC_P4_MNT" "$DST_P4_MNT"
SRC_P4_MNT=""
DST_P4_MNT=""

run fsck_msdos -fy "$(raw_part_dev "$DST_DISK" 4)"
run sync
run diskutil unmountDisk force "$DST_DISK" || true
run diskutil list "$DST_DISK"

printf '\nDone. You can eject the target card with: diskutil eject %s\n' "$DST_DISK"
