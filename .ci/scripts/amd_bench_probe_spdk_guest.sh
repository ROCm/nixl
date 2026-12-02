#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Run in a guest by the spdk-pcie job of .github/workflows/amd-bench-probe.yml:
# is the NVMe controller that SPDK serves over vfio-user on the PCI bus, and
# can its two block namespaces be used as the vm1-pcie lane will use them, a
# file system on the first and raw I/O on the second?
#
#   amd_bench_probe_spdk_guest.sh SERIAL MOUNT
#
# Prints one line a check, the word PROBE, then CHECK, STATUS and DETAIL, with
# tabs between, which 'amd_bench_probe_host.sh ingest' takes, and exits 0
# whatever they say. It writes to no device but the namespaces of the
# controller with the serial number SERIAL, which it finds by that number and
# by namespace id: the guest has QEMU's own NVMe on the PCI bus too, and a
# device's name follows neither.

set -uo pipefail

serial=${1:?the serial number of the SPDK controller}
mnt=${2:?where to mount the file system}
MIB=$((1024 * 1024))

say() {
  printf 'PROBE\tspdk.%s\t%s\t%s\n' "$1" "$2" "$(printf '%s' "$3" | tr '\t\r\n' '   ')"
}

ctrl=""
for dir in /sys/class/nvme/nvme*; do
  [ -r "$dir/serial" ] || continue
  if [ "$(tr -d '[:space:]' < "$dir/serial")" = "$serial" ]; then
    ctrl=${dir##*/}
    break
  fi
done
if [ -z "$ctrl" ]; then
  seen=$(cat /sys/class/nvme/nvme*/serial 2>/dev/null | tr -s '[:space:]' ' ')
  say controller fail "no NVMe controller has the serial number ${serial}; the guest has: ${seen:-none}"
  exit 0
fi
transport=$(cat "/sys/class/nvme/$ctrl/transport")
model=$(tr -s ' ' < "/sys/class/nvme/$ctrl/model" | sed 's/ *$//')
if [ "$transport" = pcie ]; then
  say controller pass "${ctrl} has the serial number ${serial}: '${model}', transport ${transport}"
else
  say controller fail "${ctrl} has the serial number ${serial} but its transport is ${transport}, not pcie"
fi

# What the kernel says when a controller offers more than one command set and
# a block namespace does not name its own: it then makes no block device.
if sudo -n dmesg 2>/dev/null | grep -q "nvme ${ctrl}: Command set not reported"; then
  say command-set fail "the kernel logged 'Command set not reported' for ${ctrl}: a Key Value namespace is beside the block ones"
else
  say command-set pass "the kernel reported no namespace of ${ctrl} without a command set"
fi

declare -A dev=() size=()
for block in /sys/block/nvme*; do
  [ -r "$block/device/serial" ] && [ -r "$block/nsid" ] || continue
  [ "$(tr -d '[:space:]' < "$block/device/serial")" = "$serial" ] || continue
  nsid=$(cat "$block/nsid")
  dev[$nsid]=/dev/${block##*/}
  size[$nsid]=$(($(cat "$block/size") * 512))
done
if [ -z "${dev[1]:-}" ] || [ -z "${dev[2]:-}" ]; then
  say namespaces fail "block devices of ${ctrl}: nsid 1 '${dev[1]:-none}', nsid 2 '${dev[2]:-none}'; both are needed"
  exit 0
fi
say namespaces pass "nsid 1 is ${dev[1]} ($((size[1] / MIB)) MiB), nsid 2 is ${dev[2]} ($((size[2] / MIB)) MiB)"
fs=${dev[1]}
raw=${dev[2]}

work=$(mktemp -d)
trap 'sudo -n rm -rf "$work"' EXIT
dd if=/dev/urandom of="$work/pattern" bs=1M count=64 status=none

# A file system on nsid 1, as the POSIX and AIS cases have: what is written
# is read back from the device, not from the page cache.
if sudo -n mkfs.ext4 -q -F "$fs" \
    && sudo -n mkdir -p "$mnt" \
    && sudo -n mount -o noatime "$fs" "$mnt" \
    && sudo -n chmod 1777 "$mnt" \
    && [ "$(findmnt -no SOURCE "$mnt")" = "$fs" ]; then
  if cp "$work/pattern" "$mnt/pattern" && sync \
      && sudo -n sh -c 'echo 3 > /proc/sys/vm/drop_caches' \
      && cmp -s "$work/pattern" "$mnt/pattern"; then
    say fs pass "ext4 on ${fs} at ${mnt}: 64 MiB read back as written after the caches were dropped; $(df -h --output=avail "$mnt" | tail -1 | tr -d ' ') free"
  else
    say fs fail "ext4 on ${fs} is mounted at ${mnt}, but 64 MiB did not read back as written"
  fi
  if dd if="$mnt/pattern" of="$work/direct" bs=1M iflag=direct status=none 2> "$work/direct.err" \
      && cmp -s "$work/pattern" "$work/direct"; then
    say fs-direct pass "the file reads back as written with O_DIRECT"
  else
    say fs-direct fail "an O_DIRECT read of the file failed or differs: $(head -c 200 "$work/direct.err")"
  fi
  # What the URING cases of the lane do, where the guest has fio to do it.
  if command -v fio > /dev/null; then
    if fio --name=probe --filename="$mnt/fio" --size=64M --rw=randrw --bs=4k --direct=1 \
        --ioengine=io_uring --iodepth=16 --runtime=5 --time_based --verify=crc32c \
        --output="$work/fio.txt" > /dev/null 2>&1; then
      say fs-io-uring pass "fio wrote and verified with io_uring and O_DIRECT for 5 s"
    else
      say fs-io-uring warn "fio with io_uring and O_DIRECT failed: $(grep -m1 -iE 'error|err=' "$work/fio.txt" 2>/dev/null | head -c 200)"
    fi
  else
    say fs-io-uring skip "the guest has no fio"
  fi
else
  say fs fail "ext4 could not be made on ${fs} and mounted at ${mnt}"
fi

# Raw I/O on nsid 2, as GUSLI does: 32 MiB, 1 MiB into the device.
if sudo -n dd if="$work/pattern" of="$raw" bs=1M count=32 seek=1 oflag=direct status=none 2> "$work/raw.err" \
    && sudo -n dd if="$raw" of="$work/raw" bs=1M count=32 skip=1 iflag=direct status=none 2>> "$work/raw.err" \
    && sudo -n cmp -s -n $((32 * MIB)) "$work/pattern" "$work/raw"; then
  say raw pass "32 MiB written 1 MiB into ${raw} with O_DIRECT read back as written"
else
  say raw fail "raw I/O on ${raw} failed or differs: $(head -c 200 "$work/raw.err")"
fi
exit 0
