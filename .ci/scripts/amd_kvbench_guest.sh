#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# What .github/workflows/amd-kvbench.yml does inside a rocjitsu guest: it runs
# KVBench, the tool in benchmark/kvbench, against the nixl-rocm and
# nixlbench-rocm wheels. The job sends it over ssh:
#
#   ssh -F CONFIG guest bash -s -- SUBCOMMAND [ARG...] < amd_kvbench_guest.sh
#
#   install PYTHON X.Y ARCH
#                 a venv for Python PYTHON, 3.11 or later, with the wheels,
#                 AMD's PyTorch for ROCm X.Y and its device package for the
#                 GPU architecture ARCH, and what KVBench's pyproject.toml
#                 asks for; and etcd from the guest's archive
#   run DIR       run the cases below with their files under DIR, which must
#                 be on the file system to measure; exits 1 when a required
#                 case failed
#
# Before 'install', 'install' of amd_bench_guest.sh must have left uv and the
# two wheels under ~/amd-bench, and the job the source tree the wheels were
# built from under ~/amd-kvbench/source: benchmark/kvbench and
# contrib/wheel_merge_rocm.py.
#
# The cases, in the order they run:
#
#   etcd          start an etcd server for the ranks of the perftest cases
#   imports       the wheels, PyTorch and the etcd client import, the wheel
#                 has the POSIX and UCX plugins, and the server answers
#   unit          KVBench's own unit tests
#   kvcache       'kvcache' for every model architecture among the examples
#   plan          'plan' as text for one model configuration and as JSON for
#                 a glob of them
#   profile       'profile' with the POSIX backend, WRITE and READ: KVBench
#                 has to start nixlbench with the sizes 'plan' gives, and
#                 nixlbench has to exit 0
#   ct-perftest   one traffic pattern between two ranks over UCX, in host
#                 memory: rank 1 sends 1 MiB to rank 0
#   ctp-storage   a workload of the generator with storage alone, two ranks,
#                 run by 'sequential-ct-perftest'
#   ctp-rdma      a workload with storage and UCX transfers, four ranks
#   ct-perftest-vram
#                 the pattern of ct-perftest with 64 KiB in GPU memory, both
#                 ranks on the one emulated GPU. Not required, and skipped
#                 without a usable GPU.
#
# The workloads are small: a guest is sized from a hosted runner, and the
# emulated GPU copies slowly. Results go to ~/amd-kvbench/out: 'summary.md'
# with one row a case, 'cases.tsv', what each case printed in NAME.log, each
# rank's output in NAME-rankN.log, and the JSON KVBench writes. A line of
# cases.tsv is NAME, pass, fail or skip, SECONDS, DESCRIPTION and required or
# optional, separated by tabs: amd_results_site.py makes the run's summary
# for the results site from it.

set -euo pipefail

ROOT="$HOME/amd-kvbench"
SOURCE="$ROOT/source"
KV="$SOURCE/benchmark/kvbench"
VENV="$ROOT/venv"
WORK="$ROOT/work"
OUT="$ROOT/out"
ETCD_HOST=127.0.0.1
ETCD_PORT=2379
# Seconds one KVBench command, or one rank of it, is given.
LIMIT=300
# The largest buffer 'profile' may ask nixlbench for.
PROFILE_MAX_BYTES=268435456
MODEL=examples/model_llama_3_1_8b.yaml
CONFIG=examples/block-tp1-pp1.yaml
# A model for the generator whose KV cache is 4096 bytes a token.
TINY_MODEL=(--hidden-size 256 --num-layers 4 --num-heads 4 --num-kv-heads 4 --dtype-size 2)
STORE=""
FAILED=0

root() {
  if [ "$(id -u)" -eq 0 ]; then "$@"; else sudo -n "$@"; fi
}

fail() {
  echo "::error::$1"
  exit 1
}

usage() {
  echo "amd_kvbench_guest.sh: wrong arguments; the subcommands are listed at the top of the script" >&2
  exit 2
}

# --- install ----------------------------------------------------------------

cmd_install() {
  local py=$1 xy=$2 arch=$3 pin torch index
  local uv="$HOME/amd-bench/uv-bootstrap/bin/uv" wheels="$HOME/amd-bench/wheels"
  local -a nixl bench
  shopt -s nullglob
  [[ "$py" =~ ^3\.[0-9]+$ && "$xy" =~ ^[0-9]+\.[0-9]+$ && "$arch" =~ ^gfx[0-9a-z]+$ ]] || usage
  test -x "$uv" || fail "${uv} is missing: 'install' of amd_bench_guest.sh has to run first"
  test -f "$KV/pyproject.toml" || fail "${KV} has no pyproject.toml: the job has to copy KVBench there first"
  nixl=("$wheels"/nixl_rocm-*.whl)
  bench=("$wheels"/nixlbench_rocm-*.whl)
  if [ "${#nixl[@]}" -ne 1 ] || [ "${#bench[@]}" -ne 1 ]; then
    fail "expected one nixl_rocm and one nixlbench_rocm wheel in ${wheels}, found ${#nixl[@]} and ${#bench[@]}"
  fi
  mkdir -p "$OUT" "$WORK"

  # uv supplies the requested interpreter when the guest's own python3 is
  # another version.
  "$uv" venv --python "$py" "$VENV"

  # The PyTorch the wheel's extra pins and the index it is on, from the table
  # the extras were generated from.
  pin=$(cd "$SOURCE/contrib" && "$VENV/bin/python" -c '
import sys
from wheel_merge_rocm import ROCM_PYTORCH
entry = ROCM_PYTORCH[sys.argv[1]]
print(entry.torch, entry.index_url)' "$xy") \
    || fail "contrib/wheel_merge_rocm.py of the wheels' source names no PyTorch for ROCm ${xy}"
  read -r torch index <<< "$pin"
  echo "rocm${xy} extra: torch==${torch} from ${index}"

  # Not the project itself: its 'nixl' is the CUDA build on PyPI, and its
  # 'torch' the one on PyPI too. Both come from the wheel and its extra.
  "$VENV/bin/python" - "$KV/pyproject.toml" > "$WORK/requirements.txt" <<'EOF'
import re
import sys
import tomllib

with open(sys.argv[1], "rb") as f:
    dependencies = tomllib.load(f)["project"]["dependencies"]
for dependency in dependencies:
    name = re.match(r"[A-Za-z0-9._-]+", dependency).group(0).lower()
    if name not in ("nixl", "torch"):
        print(dependency)
EOF
  cat "$WORK/requirements.txt"

  "$uv" pip install --python "$VENV/bin/python" \
    --extra-index-url "$index" --index-strategy unsafe-best-match \
    "${nixl[0]}[rocm${xy}]" "${bench[0]}" "torch[device-${arch}]==${torch}" \
    -r "$WORK/requirements.txt"
  "$uv" pip list --python "$VENV/bin/python" | tee "$OUT/pip-list.txt"
  test -x "$VENV/bin/nixlbench" || fail "the nixlbench-rocm wheel installed no nixlbench"

  if ! command -v etcd > /dev/null; then
    root env DEBIAN_FRONTEND=noninteractive apt-get update
    root env DEBIAN_FRONTEND=noninteractive \
      apt-get install -y --no-install-recommends etcd-server
  fi
  # The package starts a server of its own, on the port the 'etcd' case uses.
  root systemctl disable --now etcd > /dev/null 2>&1 || true
  etcd --version
}

# --- the cases --------------------------------------------------------------

# usage: kv SUBCOMMAND [ARG...]
# A KVBench command, from its own directory.
kv() {
  timeout --kill-after=10 "$LIMIT" "$VENV/bin/python" main.py "$@" < /dev/null
}

# usage: generate DIR [ARG...]
# A workload of KVBench's generator for the tiny model, in DIR.
generate() {
  local dir=$1
  shift
  rm -rf "$dir"
  timeout --kill-after=10 "$LIMIT" "$VENV/bin/python" test/inference_workload_matgen.py generate \
    "${TINY_MODEL[@]}" --results-dir "$dir" "$@" < /dev/null
  test -s "$dir/metadata.yaml" || fail "the generator wrote no metadata.yaml"
  cat "$dir/metadata.yaml"
  head -n 20 "$dir"/tps/*.tp
}

# usage: ranks N NAME COMMAND [ARG...]
# Starts the N ranks of a perftest as KVBench's README does on one node, each
# with its output in NAME-rankR.log, and fails unless every rank exits 0.
# The ranks are the only background jobs of the case's shell.
ranks() {
  local n=$1 name=$2 r status rc=0
  local -a pids=()
  shift 2
  export WORLD_SIZE=$n
  # Rank 0 deletes the prefix when it starts, so each run has its own.
  export NIXL_ETCD_NAMESPACE="/nixl/kvbench/${name}-${RANDOM}"
  for r in $(seq 0 $((n - 1))); do
    RANK=$r timeout --kill-after=10 "$LIMIT" "$@" > "$OUT/${name}-rank${r}.log" 2>&1 < /dev/null &
    pids+=("$!")
  done
  for _ in "${pids[@]}"; do
    status=0
    wait -n || status=$?
    if [ "$status" -ne 0 ] && [ "$rc" -eq 0 ]; then
      rc=1
      echo "a rank ended with exit status ${status} (124 is the limit of ${LIMIT} s)"
      # The others would wait at a barrier for the one that is gone.
      kill "${pids[@]}" 2> /dev/null || true
    fi
  done
  if [ "$rc" -eq 0 ]; then
    # Rank 0 prints the tables.
    cat "$OUT/${name}-rank0.log"
  else
    for r in $(seq 0 $((n - 1))); do
      echo "--- the end of rank ${r}'s output"
      tail -n 40 "$OUT/${name}-rank${r}.log"
    done
  fi
  return "$rc"
}

# usage: results FILE
# Requires the JSON rank 0 of 'sequential-ct-perftest' writes to hold results.
results() {
  "$VENV/bin/python" - "$1" <<'EOF'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    iterations = json.load(f).get("iterations_results") or []
if not iterations or not all(iterations):
    sys.exit(f"{sys.argv[1]} has no result for an iteration")
print(f"{len(iterations)} iteration(s) of {len(iterations[0])} traffic pattern(s)")
EOF
}

case_etcd() {
  rm -rf "$WORK/etcd" "$WORK/etcd.pid"
  etcd --data-dir "$WORK/etcd" \
    --listen-client-urls "http://${ETCD_HOST}:${ETCD_PORT}" \
    --advertise-client-urls "http://${ETCD_HOST}:${ETCD_PORT}" \
    > "$OUT/etcd.log" 2>&1 < /dev/null &
  echo "$!" > "$WORK/etcd.pid"
  for _ in $(seq 1 60); do
    if (exec 3<> "/dev/tcp/${ETCD_HOST}/${ETCD_PORT}") 2> /dev/null; then
      echo "etcd listens on ${ETCD_HOST}:${ETCD_PORT}"
      return 0
    fi
    kill -0 "$(cat "$WORK/etcd.pid")" 2> /dev/null || break
    sleep 0.5
  done
  tail -n 20 "$OUT/etcd.log"
  fail "etcd did not start listening on ${ETCD_HOST}:${ETCD_PORT}"
}

stop_etcd() {
  if [ -s "$WORK/etcd.pid" ]; then kill "$(cat "$WORK/etcd.pid")" 2> /dev/null || true; fi
}

# Also loads PyTorch once before the ranks do: a rank that is 30 s behind the
# others at the first barrier fails the perftest's health check.
case_imports() {
  timeout --kill-after=10 "$LIMIT" "$VENV/bin/python" - "$ETCD_HOST" "$ETCD_PORT" <<'EOF'
import sys

import etcd3
import numpy
import torch

from nixl._api import nixl_agent, nixl_agent_config

print(f"python {sys.version.split()[0]}, numpy {numpy.__version__}, torch {torch.__version__}")
print(f"torch sees a GPU: {torch.cuda.is_available()}")
agent = nixl_agent("kvbench-imports", nixl_agent_config(backends=[]))
plugins = sorted(agent.get_plugin_list())
print("NIXL plugins: " + ", ".join(plugins))
missing = [name for name in ("POSIX", "UCX") if name not in plugins]
if missing:
    sys.exit("the wheel lacks the plugin(s) KVBench needs: " + ", ".join(missing))
status = etcd3.client(host=sys.argv[1], port=int(sys.argv[2])).status()
print(f"etcd {status.version} answers the Python client")
EOF
}

case_unit() {
  cd "$KV"
  timeout --kill-after=10 "$LIMIT" "$VENV/bin/python" -m pytest -q -p no:cacheprovider \
    test/test_kvcache.py test/test_nixlbench_args.py < /dev/null
}

# 'kvcache', 'plan' and 'profile' report a problem with their arguments and
# still exit 0, so each is held to what it prints.
case_kvcache() {
  local model out
  local -a models
  shopt -s nullglob
  cd "$KV"
  models=(examples/model_*.yaml)
  [ "${#models[@]}" -gt 0 ] || fail "KVBench has no model architecture among its examples"
  for model in "${models[@]}"; do
    out=$(kv kvcache --model "$model" --model_config "$CONFIG")
    printf '%s\n' "$out"
    grep -q "IO Size" <<< "$out" || fail "kvcache printed no table for ${model}"
  done
}

# usage: plans FILE COUNT
# Requires FILE to hold COUNT plans of 'plan --format json' for the POSIX
# backend, each with the buffer its batch and block sizes need. The log lines
# NIXL writes to stdout may precede the JSON.
plans() {
  "$VENV/bin/python" - "$1" "$2" "$PROFILE_MAX_BYTES" <<'EOF'
import json
import re
import sys

path, count, limit = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
with open(path, encoding="utf-8") as f:
    text = f.read()
start = re.search(r"^\[", text, flags=re.MULTILINE)
if start is None:
    sys.exit(f"{path} holds no JSON list of plans")
plans, _ = json.JSONDecoder().raw_decode(text, start.start())
if len(plans) != count:
    sys.exit(f"{path} holds {len(plans)} plan(s), not {count}")
for plan in plans:
    block, batch, total = (plan[key] for key in ("max_block_size", "max_batch_size", "total_buffer_size"))
    print(f"{plan['config_file']}: {plan['backend']}, batches of {batch} blocks of {block} bytes")
    if plan["backend"] != "POSIX" or block <= 0 or batch <= 0 or total != block * batch:
        sys.exit(f"the plan for {plan['config_file']} is not one nixlbench can run")
    if count == 1 and total > limit:
        sys.exit(f"the plan asks for a buffer of {total} bytes, more than the {limit} this guest is given")
if count == 1:
    print(f"SIZES={plans[0]['max_block_size']} {plans[0]['max_batch_size']}")
EOF
}

case_plan() {
  local out
  local -a configs
  shopt -s nullglob
  cd "$KV"
  out=$(kv plan --model "$MODEL" --model_config "$CONFIG" --backend POSIX --source memory)
  printf '%s\n' "$out"
  grep -q -- "--backend POSIX" <<< "$out" || fail "plan printed no nixlbench command"
  configs=(examples/block-*.yaml)
  kv plan --model "$MODEL" --model_configs 'examples/block-*.yaml' --backend POSIX \
    --source memory --format json > "$OUT/plan.json"
  plans "$OUT/plan.json" "${#configs[@]}"
}

# 'profile' discards nixlbench's exit status, so nixlbench is started through
# a launcher that keeps it, and the arguments it was given.
case_profile() {
  local op from sizes block batch argv want
  # One request of 256 tokens: 16 blocks of 1 MiB with this model.
  local -a workload=(--model "$MODEL" --model_config "$CONFIG" --backend POSIX --isl 256 --num_requests 1)
  cd "$KV"
  mkdir -p "$WORK/bin"
  cat > "$WORK/bin/nixlbench" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" > "\${KVBENCH_NIXLBENCH_LOG:?}.argv"
rc=0
"$VENV/bin/nixlbench" "\$@" || rc=\$?
echo "\$rc" > "\${KVBENCH_NIXLBENCH_LOG}.status"
exit "\$rc"
EOF
  chmod +x "$WORK/bin/nixlbench"
  export PATH="$WORK/bin:$PATH"

  # nixlbench fills a file with what READ expects only when the file is
  # shorter than the buffer, hence one directory per operation.
  for op in WRITE READ; do
    from="memory"
    if [ "$op" = READ ]; then from="file"; fi
    kv plan "${workload[@]}" --source "$from" --format json > "$OUT/profile-${op}-plan.json"
    sizes=$(plans "$OUT/profile-${op}-plan.json" 1 | tee /dev/stderr | sed -n 's/^SIZES=//p')
    read -r block batch <<< "$sizes"
    [[ "$block" =~ ^[0-9]+$ && "$batch" =~ ^[0-9]+$ ]] || fail "plan gave no sizes for ${op}"

    rm -rf "${STORE:?}/profile/${op}"
    mkdir -p "$STORE/profile/${op}"
    export KVBENCH_NIXLBENCH_LOG="$OUT/profile-${op}-nixlbench"
    rm -f "${KVBENCH_NIXLBENCH_LOG}.argv" "${KVBENCH_NIXLBENCH_LOG}.status"
    kv profile "${workload[@]}" --source "$from" --num_iter 64 --warmup_iter 16 \
      --filepath "$STORE/profile/${op}"
    test -s "${KVBENCH_NIXLBENCH_LOG}.status" || fail "profile did not start nixlbench for ${op}"
    argv=" $(cat "${KVBENCH_NIXLBENCH_LOG}.argv") "
    echo "nixlbench was started with:${argv}"
    [ "$(cat "${KVBENCH_NIXLBENCH_LOG}.status")" = 0 ] \
      || fail "the nixlbench that profile started for ${op} ended with exit status $(cat "${KVBENCH_NIXLBENCH_LOG}.status")"
    for want in "--backend POSIX" "--max_block_size ${block}" "--max_batch_size ${batch}" \
        "--filepath ${STORE}/profile/${op}"; do
      [[ "$argv" == *" ${want} "* ]] || fail "profile started nixlbench for ${op} without '${want}'"
    done
    if [ "$op" = READ ]; then
      [[ "$argv" == *" --op_type READ "* ]] || fail "profile started nixlbench without '--op_type READ' for a file source"
    fi
  done
}

# usage: ct_perftest NAME MEM-TYPE SIZE
# Rank 1 sends SIZE to rank 0. Without --verify-buffers: that check reads
# '.buf' of the tensor a receiver holds and expects the sender's rank in a
# buffer that is only ever filled with zeros, so it cannot pass.
ct_perftest() {
  local name=$1 dir="$WORK/$1"
  cd "$KV"
  rm -rf "$dir"
  mkdir -p "$dir"
  printf '0 0\n%s 0\n' "$3" > "$dir/matrix.txt"
  cat > "$dir/config.yaml" <<EOF
iters: 4
warmup_iters: 1
traffic_pattern:
  matrix_file: ${dir}/matrix.txt
  mem_type: $2
EOF
  ranks 2 "$name" "$VENV/bin/python" main.py ct-perftest "$dir/config.yaml"
}

case_ct_perftest() {
  ct_perftest ct-perftest cpu 1M
}

case_ct_perftest_vram() {
  ct_perftest ct-perftest-vram cuda 64K
}

# Each of the two ranks reads 2 MiB and writes 2 MiB in each of two patterns.
case_ctp_storage() {
  local dir="$WORK/ctp-storage"
  cd "$KV"
  generate "$dir" --isl-mean 2048 --isl-scale 0 --min-isl 2048 --max-isl 2048 \
    --num-user-requests 2 --batch-size 1 \
    --num-prefill-nodes 1 --num-decode-nodes 0 --ppn 2 --prefill-tp 2 \
    --storage-only --prefix-hit-rate 0.5 --mem-type cpu --iters 2 --isolation-iters 2
  rm -rf "${STORE:?}/ctp-storage"
  ranks 2 ctp-storage "$VENV/bin/python" main.py sequential-ct-perftest "$dir/metadata.yaml" \
    --storage-backend POSIX --storage-path "$STORE/ctp-storage" --warmup-iters 2 \
    --json-output-path "$OUT/ctp-storage.json"
  results "$OUT/ctp-storage.json"
}

# Ranks 0 and 1 each read 2 MiB, send 4 MiB to ranks 2 and 3 and write 2 MiB.
case_ctp_rdma() {
  local dir="$WORK/ctp-rdma"
  cd "$KV"
  generate "$dir" --isl-mean 2048 --isl-scale 0 --min-isl 2048 --max-isl 2048 \
    --num-user-requests 2 --batch-size 1 \
    --num-prefill-nodes 1 --num-decode-nodes 1 --ppn 2 --prefill-tp 2 --decode-tp 2 \
    --prefix-hit-rate 0.5 --mem-type cpu --iters 2 --isolation-iters 2
  rm -rf "${STORE:?}/ctp-rdma"
  ranks 4 ctp-rdma "$VENV/bin/python" main.py sequential-ct-perftest "$dir/metadata.yaml" \
    --storage-backend POSIX --storage-path "$STORE/ctp-rdma" --warmup-iters 2 \
    --json-output-path "$OUT/ctp-rdma.json"
  results "$OUT/ctp-rdma.json"
}

# A bound GPU is a named node in the KFD topology.
gpu_usable() {
  grep -qs . /sys/class/kfd/kfd/topology/nodes/*/name && [ -r /dev/kfd ] && [ -w /dev/kfd ]
}

# --- run --------------------------------------------------------------------

# usage: record NAME pass|fail|skip SECONDS DESCRIPTION required|optional
record() {
  printf '%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5" >> "$OUT/cases.tsv"
}

# usage: run_case NAME required|optional DESCRIPTION FUNCTION
# The case runs in a subshell of its own with errexit, which a function called
# on the left of '||' would not have.
run_case() {
  local name=$1 need=$2 description=$3 start rc status
  shift 3
  echo "::group::${name}: ${description}"
  start=$(date +%s)
  set +e
  ( set -e; "$@" ) 2>&1 | tee "$OUT/${name}.log"
  rc=${PIPESTATUS[0]}
  set -e
  echo "::endgroup::"
  if [ "$rc" -eq 0 ]; then
    status=pass
  elif [ "$need" = required ]; then
    status=fail
    FAILED=1
    echo "::error title=KVBench ${name}::the case failed with exit status ${rc}; see its output above and ${name}.log in the results"
  else
    status=fail
    echo "::warning title=KVBench ${name}::the case failed with exit status ${rc}; it is not required"
  fi
  echo "${name}: ${status}"
  record "$name" "$status" "$(($(date +%s) - start))" "$description" "$need"
}

summary() {
  local name status seconds description need
  {
    echo "### KVBench in the guest"
    echo
    echo "| Case | Result | Seconds | What it runs |"
    echo "| --- | --- | --- | --- |"
    while IFS=$'\t' read -r name status seconds description need; do
      if [ "$status" = fail ] && [ "$need" = optional ]; then status="fail (allowed)"; fi
      echo "| \`${name}\` | ${status} | ${seconds} | ${description} |"
    done < "$OUT/cases.tsv"
  } > "$OUT/summary.md"
  cat "$OUT/summary.md"
}

cmd_run() {
  local vram="ct-perftest: 64 KiB between two ranks over UCX, GPU memory"
  [[ "$1" =~ ^/[A-Za-z0-9_./-]+$ ]] || usage
  STORE=$1
  test -x "$VENV/bin/python" || fail "${VENV} is missing: 'install' has to run first"
  mkdir -p "$OUT" "$WORK" "$STORE"
  : > "$OUT/cases.tsv"
  # KVBench's container sets it: the etcd client's generated code predates
  # the protobuf it is installed with.
  export PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python
  export NIXL_ETCD_ENDPOINTS="http://${ETCD_HOST}:${ETCD_PORT}"
  export PATH="$VENV/bin:$PATH"
  trap stop_etcd EXIT

  run_case etcd required "An etcd server for the ranks of the perftest cases" case_etcd
  run_case imports required "The wheels, PyTorch and the etcd client import; the server answers" case_imports
  run_case unit required "KVBench's unit tests" case_unit
  run_case kvcache required "kvcache for every example model architecture" case_kvcache
  run_case plan required "plan as text, and as JSON for a glob of model configurations" case_plan
  run_case profile required "profile with the POSIX backend, WRITE and READ, through nixlbench" case_profile
  run_case ct-perftest required "ct-perftest: 1 MiB between two ranks over UCX, host memory" case_ct_perftest
  run_case ctp-storage required "sequential-ct-perftest: a generated storage workload, two ranks" case_ctp_storage
  run_case ctp-rdma required "sequential-ct-perftest: a generated storage and UCX workload, four ranks" case_ctp_rdma
  if gpu_usable; then
    run_case ct-perftest-vram optional "$vram" case_ct_perftest_vram
  else
    echo "::warning title=KVBench ct-perftest-vram::the guest has no usable GPU, so the case in GPU memory is skipped"
    record ct-perftest-vram skip 0 "$vram" optional
  fi

  summary
  [ "$FAILED" -eq 0 ]
}

main() {
  case "${1:-}:$#" in
    install:4) shift; cmd_install "$@" ;;
    run:2) shift; cmd_run "$@" ;;
    *) usage ;;
  esac
}

# The last line: the script is read from stdin, which must hold nothing more
# by the time a command of it could read from there.
main "$@"
