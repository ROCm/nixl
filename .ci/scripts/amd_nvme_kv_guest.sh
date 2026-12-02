#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Run in the guest by .github/workflows/amd-nvme-kv.yml: the tests of the
# NVME_KV plugin and nixlbench with its NVME_KV backend, on the Key Value
# namespace of the controller with a given serial number.
#
#   amd_nvme_kv_guest.sh SERIAL BUNDLE ROUNDS
#
# BUNDLE is the directory contrib/Dockerfile.nvme-kv builds: bin/, lib/ and
# deps/. ROUNDS is the number of soak rounds, in host and in GPU memory.
#
# Prints one line a check, the word PROBE, then CHECK, STATUS and DETAIL, with
# tabs between, which 'amd_bench_probe_host.sh ingest' takes, and exits 0
# whatever they say. What each program printed is kept in BUNDLE/logs. It
# writes keys to that one namespace and to nothing else; the plugin refuses a
# namespace that is not a Key Value one.

set -uo pipefail

serial=${1:?the serial number of the SPDK controller}
bundle=${2:?the directory with bin/, lib/ and deps/}
rounds=${3:?the number of soak rounds}

say() {
  printf 'PROBE\tkv.%s\t%s\t%s\n' "$1" "$2" "$(printf '%s' "$3" | tr '\t\r\n' '   ')"
}

logs="$bundle/logs"
mkdir -p "$logs"
# Artifact upload drops the execute bits.
chmod +x "$bundle"/bin/*
libs="$bundle/lib:$bundle/lib/plugins:$bundle/deps:/opt/rocm/lib"
plugins="$bundle/lib/plugins"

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
# A Key Value namespace has a generic device and no block device. With NVMe
# multipath, which the guest's kernel has on, the device is the subsystem's
# and not the controller's.
dev=""
for node in "/sys/class/nvme/$ctrl"/ng* /sys/class/nvme-subsystem/*/ng*; do
  [ -e "$node" ] || continue
  case "$node" in
    /sys/class/nvme-subsystem/*) [ -e "${node%/*}/$ctrl" ] || continue ;;
  esac
  dev=/dev/${node##*/}
  break
done
if [ -z "$dev" ] || [ ! -c "$dev" ]; then
  say controller fail "${ctrl} has the serial number ${serial} but no generic namespace device"
  exit 0
fi
say controller pass "${ctrl} has the serial number ${serial}; its namespace is ${dev}: $(sudo -n dmesg | grep "nvme ${ctrl}: block device" | tail -n 1 | sed 's/^\[[^]]*\] //')"

# As root: the generic device is root's. The library path is passed on,
# because sudo does not keep it.
run() {
  sudo -n env LD_LIBRARY_PATH="$libs" NIXL_PLUGIN_DIR="$plugins" timeout "$1" "${@:2}"
}

# What needs no device.
if LD_LIBRARY_PATH="$libs" "$bundle/bin/nvme_kv_key_test" > "$logs/key-test.log" 2>&1; then
  say key-tests pass "$(grep -F '[  PASSED  ]' "$logs/key-test.log" | tail -n 1)"
else
  say key-tests fail "nvme_kv_key_test failed: $(grep -F '[  FAILED  ]' "$logs/key-test.log" | head -n 3 | tr '\n' ' ')"
fi

# The device test with the soak, in host and in GPU memory. One check for
# each group of its lines, so that the summary says which part failed.
rc=0
run 1500 "$bundle/bin/nixl_nvme_kv_test" "$dev" --vram --soak "$rounds" > "$logs/device-test.log" 2>&1 || rc=$?
group() {
  local name=$1 pattern=$2 total failed
  total=$(grep -cE "^(PASS|FAIL) ${pattern}" "$logs/device-test.log")
  failed=$(grep -E "^FAIL ${pattern}" "$logs/device-test.log" | head -n 2 | tr '\n' ' ')
  if [ "$total" -eq 0 ]; then
    say "$name" fail "the device test printed nothing for it; it ended with exit status ${rc}: $(tail -n 2 "$logs/device-test.log" | tr '\n' ' ')"
  elif [ -n "$failed" ]; then
    say "$name" fail "$failed"
  else
    say "$name" pass "${total} checks: $(grep -E "^PASS ${pattern}" "$logs/device-test.log" | tail -n 1 | sed 's/^PASS //')"
  fi
}
group device-host '(a device|hex key|device id|batch|missing key)'
group device-hashed-key 'hashed key'
group device-vram 'vram:'
group soak-host 'host soak'
group soak-vram 'vram soak'
if [ "$rc" -ne 0 ] && ! grep -q '^FAIL ' "$logs/device-test.log"; then
  say device-test fail "nixl_nvme_kv_test ended with exit status ${rc} and no FAIL line: $(tail -n 2 "$logs/device-test.log" | tr '\n' ' ')"
fi

# nixlbench: 4 KiB to 64 KiB in batches of 1 to 4 is 15 rows. A READ writes
# its keys first, at each block size.
bench() {
  local op=$1 mem=$2 name log rows rc=0
  name="nixlbench-$(echo "$op-$mem" | tr '[:upper:]' '[:lower:]')"
  log="$logs/$name.log"
  run 600 "$bundle/bin/nixlbench" --backend NVME_KV --nvme_kv_device_name "$dev" \
    --op_type "$op" --initiator_seg_type "$mem" \
    --start_block_size 4096 --max_block_size 65536 --start_batch_size 1 --max_batch_size 4 \
    --num_iter 64 --warmup_iter 8 --total_buffer_size 1048576 > "$log" 2>&1 || rc=$?
  rows=$(grep -cE '^[0-9]+ +[0-9]+ +[0-9.]+ ' "$log")
  if [ "$rc" -eq 0 ] && [ "$rows" -eq 15 ]; then
    say "$name" pass "15 rows; 64 KiB in batches of 4: $(grep -E '^65536 +4 ' "$log" | awk '{ printf "%s GB/s, %s us", $3, $4 }')"
  else
    say "$name" fail "exit status ${rc}, ${rows} of 15 rows: $(grep -iE 'error|fail' "$log" | head -n 2 | tr '\n' ' ')"
  fi
}
bench WRITE DRAM
bench READ DRAM
bench WRITE VRAM
bench READ VRAM
exit 0
