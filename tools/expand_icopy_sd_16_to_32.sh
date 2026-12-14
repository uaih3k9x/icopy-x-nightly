#!/usr/bin/env bash
set -euo pipefail

# iCopy-X 16G -> 32G SD-card expander for macOS.
#
# This script does not create a 16G/32G image file on the Mac. It streams from
# the 16G source card to the 32G target card, then expands/recreates filesystems
# on the target card only.
#
# Default devices are the ones observed on 2026-05-05:
#   source 16G card: /dev/disk6
#   target 32G card: /dev/disk4
#
# Override if disk numbers changed:
#   sudo env SRC_DISK=/dev/disk6 DST_DISK=/dev/disk4 bash tools/expand_icopy_sd_16_to_32.sh

SRC_DISK="${SRC_DISK:-/dev/disk6}"
DST_DISK="${DST_DISK:-/dev/disk4}"

# Partition layout in 512-byte sectors.
# p1 stays unchanged: boot FAT partition, 40 MiB.
# p2 grows to the old p3 start, consuming the old 500 MiB gap.
# p3 grows to 4 GiB.
# p4 is recreated as FAT32 and fills the rest of the 32G card.
P1_START=49152
P1_SIZE=81920
P2_START=131072
P2_SIZE=4458496
P3_START=4589568
P3_SIZE=8388608
P4_START=$((P3_START + P3_SIZE))

# Copy from sector 0 through the end of the original p3.
# Original p4 starts at sector 7802880, exactly 3810 MiB.
COPY_PREFIX_MIB=3810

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
  # e2fsck returns 1 when filesystem errors were corrected. That is expected
  # after copying a live-ish userdata filesystem with a pending journal.
  if [[ "$rc" -eq 0 || "$rc" -eq 1 ]]; then
    return 0
  fi
  return "$rc"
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

raw_part_dev() {
  raw_disk "$(part_dev "$1" "$2")"
}

plist_value() {
  local dev="$1"
  local key="$2"
  diskutil info -plist "$dev" | plutil -extract "$key" raw -o - - 2>/dev/null
}

disk_bytes() {
  local value
  value="$(plist_value "$1" Size || true)"
  if [[ -z "${value:-}" ]]; then
    value="$(plist_value "$1" TotalSize || true)"
  fi
  [[ -n "${value:-}" ]] || die "cannot determine size for $1"
  printf '%s\n' "$value"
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

require_file() {
  [[ -x "$1" ]] || die "missing executable: $1
Install it with:
  brew install e2fsprogs"
}

require_external_disk() {
  local disk="$1"
  diskutil info "$disk" | grep -q 'Device Location:.*External' ||
    die "$disk is not reported as an external disk"
}

verify_source_layout() {
  local s1 s2 s3 s4
  s1="$(part_dev "$SRC_DISK" 1)"
  s2="$(part_dev "$SRC_DISK" 2)"
  s3="$(part_dev "$SRC_DISK" 3)"
  s4="$(part_dev "$SRC_DISK" 4)"

  [[ "$(part_offset_sectors "$s1")" -eq "$P1_START" ]] || die "$s1 start does not match expected layout"
  [[ "$(part_size_sectors "$s1")" -eq "$P1_SIZE" ]] || die "$s1 size does not match expected layout"
  [[ "$(part_offset_sectors "$s2")" -eq 131072 ]] || die "$s2 start does not match expected layout"
  [[ "$(part_size_sectors "$s2")" -eq 3481601 ]] || die "$s2 size does not match expected layout"
  [[ "$(part_offset_sectors "$s3")" -eq "$P3_START" ]] || die "$s3 start does not match expected layout"
  [[ "$(part_size_sectors "$s3")" -eq 3213312 ]] || die "$s3 size does not match expected layout"
  [[ "$(part_offset_sectors "$s4")" -eq 7802880 ]] || die "$s4 start does not match expected layout"
  [[ "$(part_size_sectors "$s4")" -eq 23146496 ]] || die "$s4 size does not match expected layout"
}

wait_for_partitions() {
  local disk="$1"
  local i
  for i in 1 2 3 4 5 6 7 8 9 10; do
    if [[ -e "$(part_dev "$disk" 1)" &&
          -e "$(part_dev "$disk" 2)" &&
          -e "$(part_dev "$disk" 3)" &&
          -e "$(part_dev "$disk" 4)" ]]; then
      return 0
    fi
    sleep 1
    diskutil list "$disk" >/dev/null || true
  done
  die "macOS did not expose all target partitions for $disk"
}

verify_target_layout() {
  local p4_size="$1"
  local d1 d2 d3 d4
  d1="$(part_dev "$DST_DISK" 1)"
  d2="$(part_dev "$DST_DISK" 2)"
  d3="$(part_dev "$DST_DISK" 3)"
  d4="$(part_dev "$DST_DISK" 4)"

  [[ "$(part_offset_sectors "$d1")" -eq "$P1_START" ]] || die "$d1 start mismatch after repartition"
  [[ "$(part_size_sectors "$d1")" -eq "$P1_SIZE" ]] || die "$d1 size mismatch after repartition"
  [[ "$(part_offset_sectors "$d2")" -eq "$P2_START" ]] || die "$d2 start mismatch after repartition"
  [[ "$(part_size_sectors "$d2")" -eq "$P2_SIZE" ]] || die "$d2 size mismatch after repartition"
  [[ "$(part_offset_sectors "$d3")" -eq "$P3_START" ]] || die "$d3 start mismatch after repartition"
  [[ "$(part_size_sectors "$d3")" -eq "$P3_SIZE" ]] || die "$d3 size mismatch after repartition"
  [[ "$(part_offset_sectors "$d4")" -eq "$P4_START" ]] || die "$d4 start mismatch after repartition"
  [[ "$(part_size_sectors "$d4")" -eq "$p4_size" ]] || die "$d4 size mismatch after repartition"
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
[[ "$SRC_DISK" != "$DST_DISK" ]] || die "source and target disk are the same"
[[ -e "$SRC_DISK" ]] || die "source disk not found: $SRC_DISK"
[[ -e "$DST_DISK" ]] || die "target disk not found: $DST_DISK"

require_cmd diskutil
require_cmd fdisk
require_cmd dd
require_cmd newfs_msdos
require_cmd mount_msdos
require_cmd fsck_msdos
require_cmd rsync
require_cmd plutil
require_file "$E2FSCK"
require_file "$RESIZE2FS"

require_external_disk "$SRC_DISK"
require_external_disk "$DST_DISK"

SRC_BYTES="$(disk_bytes "$SRC_DISK")"
DST_BYTES="$(disk_bytes "$DST_DISK")"
SRC_SECTORS=$((SRC_BYTES / 512))
DST_SECTORS=$((DST_BYTES / 512))
P4_SIZE=$((DST_SECTORS - P4_START))

[[ "$SRC_SECTORS" -ge 30000000 && "$SRC_SECTORS" -le 33000000 ]] ||
  die "source does not look like a 16G card: $SRC_DISK has $SRC_SECTORS sectors"
[[ "$DST_SECTORS" -ge 60000000 ]] ||
  die "target does not look like a 32G card: $DST_DISK has $DST_SECTORS sectors"
[[ "$P4_SIZE" -gt 23146496 ]] ||
  die "target is too small to expand p4"

verify_source_layout

cat <<EOF

About to erase and rewrite the target card.

Source, read-only by this script:
  $SRC_DISK  ($SRC_BYTES bytes, $SRC_SECTORS sectors)

Target, WILL BE ERASED:
  $DST_DISK  ($DST_BYTES bytes, $DST_SECTORS sectors)

New target layout:
  p1 boot     start=$P1_START   size=$P1_SIZE sectors        unchanged
  p2 rootfs   start=$P2_START  size=$P2_SIZE sectors        expanded
  p3 userdata start=$P3_START size=$P3_SIZE sectors        expanded to 4 GiB
  p4 ICOPY-X  start=$P4_START size=$P4_SIZE sectors        rest of card

EOF

diskutil list "$SRC_DISK"
diskutil list "$DST_DISK"

DST_NAME="$(basename "$DST_DISK")"
printf '\nType "ERASE %s" to continue: ' "$DST_NAME"
read -r CONFIRM
[[ "$CONFIRM" == "ERASE $DST_NAME" ]] || die "cancelled"

printf '\n[1/6] Unmounting cards\n'
run diskutil unmountDisk force "$SRC_DISK" || true
run diskutil unmountDisk force "$DST_DISK" || true

printf '\n[2/6] Copying hidden boot area + boot/rootfs/userdata from source to target\n'
printf 'This writes about %s MiB. On macOS, press Ctrl-T to show dd progress.\n' "$COPY_PREFIX_MIB"
run dd if="$(raw_disk "$SRC_DISK")" of="$(raw_disk "$DST_DISK")" bs=1m count="$COPY_PREFIX_MIB"
run sync

printf '\n[3/6] Rewriting target MBR partition table\n'
run diskutil unmountDisk force "$DST_DISK" || true
fdisk -e "$DST_DISK" <<EOF
edit 2
83
n
$P2_START
$P2_SIZE
edit 3
83
n
$P3_START
$P3_SIZE
edit 4
83
n
$P4_START
$P4_SIZE
write
quit
EOF
run sync
run diskutil unmountDisk force "$DST_DISK" || true
run diskutil list "$DST_DISK"
wait_for_partitions "$DST_DISK"
verify_target_layout "$P4_SIZE"

printf '\n[4/6] Checking and expanding ext filesystems on target p2/p3\n'
for n in 2 3; do
  dev="$(part_dev "$DST_DISK" "$n")"
  run diskutil unmount "$dev" || true
  run_e2fsck "$E2FSCK" -f -y "$dev"
  run "$RESIZE2FS" "$dev"
  run_e2fsck "$E2FSCK" -f -y "$dev"
done

printf '\n[5/6] Recreating target p4 as FAT32 and copying ICOPY-X files\n'
run diskutil unmountDisk force "$DST_DISK" || true
run newfs_msdos -F 32 -v ICOPY-X "$(raw_part_dev "$DST_DISK" 4)"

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

printf '\n[6/6] Final FAT check and summary\n'
run fsck_msdos -fy "$(raw_part_dev "$DST_DISK" 4)"
run sync
run diskutil unmountDisk force "$DST_DISK" || true
run diskutil list "$DST_DISK"

cat <<EOF

Done.

The 16G source card was only read. The 32G target card now has:
  p1 boot unchanged
  p2 rootfs expanded
  p3 userdata expanded
  p4 ICOPY-X recreated as FAT32 and filled with the source p4 files

You can now eject the target card:
  diskutil eject $DST_DISK

EOF
