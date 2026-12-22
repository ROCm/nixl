#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# The runner side of a lane of .github/workflows/amd-bench-vm.yml, around the
# steps in which qemu-tool-action boots the lane's rocjitsu stack and takes it
# down: it names the fleet layers to boot, checks what was booted, prepares
# the guests through amd_bench_guest.sh, and collects what the bench runner
# needs and what the diagnostics keep. 'render' serves
# amd-bench-container.yml as well.
#
#   amd_bench_stack.sh SUBCOMMAND
#
#   layers         name the lane's stack and its fleet layers for the boot
#   pins           note the overlays' image pins for the run-meta
#   override       fabric lanes: write the compose override that selects the
#                  NIC backend
#   ernic-image    fabric lanes: check the pinned NIC server image has the
#                  backend and takes the backend string
#   fleet-check    check the boot used the lane's layers and the pinned
#                  images
#   compose-merge  fabric lanes: check compose replaced what the override names
#   backend-check  fabric lanes: check the NIC server runs the backend
#   ssh            write the guests' ssh configuration from the action's
#                  manifest and check each guest answers
#   rocm           check the guests' ROCm version
#   gpu            stage the GPU firmware and load amdgpu; a failure withholds
#                  'gpu' and does not fail
#   facts          record the runner's and the guests' CPU and what
#                  peer-to-peer DMA in the guests rests on; never fails
#   prepare        the lane's own preparation of drives and NICs
#   install        install the wheels in every guest, or the integration
#                  build when the job has one
#   preflight      require 'nixlbench --version' to run in every guest
#   libfabric      vm2-net: install libfabric in the guests for the LIBFABRIC
#                  plugin; a guest without it withholds 'libfabric' and does
#                  not fail
#   render         write env.json and run-meta.json and validate them
#   diagnostics    collect logs and state; never fails
#   spdk-check     the SPDK lanes: check the SPDK server's image and record
#                  what it serves
#   fabric-down    vm1-fabric and vm1-fabric-kv: unmount and disconnect; never
#                  fails
#
# The steps select the NIC backend as amd-bench-probe.yml does; change them
# together.
#
# From the workflow: LANE, ROCM_VERSION, QEMU_MINIMAL_REF, RUN_META, and for
# the VM lanes PYTHON_VERSION, UV_VERSION, GUEST_ROCM, BENCH_DIAG, and either
# NIXL_WHEEL and NIXLBENCH_WHEEL or, for a lane of the integration build,
# NIXL_BUNDLE: the directory the bundle was downloaded to. From the boot step's outputs: FLEET_XML and VM_COUNT
# for 'fleet-check', and VM_MANIFEST for 'ssh'.
#
# State between steps is kept under $RUNNER_TEMP/amd-bench: 'withhold' (one
# need per line), 'env-set' and 'meta-set' (NAME=VALUE lines for
# 'amd_bench_ci.py env --set' and 'meta --set'), 'meta-set-int', the action's
# manifest of the guests, their ssh configuration and the name of the raw
# device.

set -euo pipefail

: "${LANE:?set LANE to the lane this job runs}"
: "${RUNNER_TEMP:?}" "${GITHUB_WORKSPACE:?}"

work="${RUNNER_TEMP}/amd-bench"
scripts="${GITHUB_WORKSPACE}/.ci/scripts"
SSH_CONFIG="${work}/guest-ssh-config"
BENCH_DIAG=${BENCH_DIAG:-${GITHUB_WORKSPACE}/bench-diagnostics}

# What qemu-tool gives the first NIC server of a fleet. The override restates
# them, and backend-check compares them with the generated file.
ERNIC_SOCK=/run/vfu/ernic-1.sock
ERNIC_STATS=/run/ernic-stats/ernic-1.stats
ERNIC_MAC='72:6f:63:6d:00:01'
# qemu-tool's defaults, which rocm-golden.xml leaves alone: guest N's emulated
# NIC has a MAC with this prefix and the address ERNIC_SUBNET.(10+N).
ERNIC_MAC_PREFIX='72:6f:63:6d'
ERNIC_SUBNET=192.168.100
# Where the nvmeof target answers: any free address of the NIC's subnet.
ERNIC_PEER_IP=192.168.100.1
# The target's default NQN.
NVMEOF_NQN=nvmet-test
# The target answers no ARP, so the guest is given a neighbour entry; any
# link-layer address does.
NVMEOF_NEIGH_MAC='02:00:00:00:c0:01'
# nsid 1 holds the file system, nsid 2 is the raw device and nsid 3 the Key
# Value namespace. The geometries are those of the string: NSID:LBA:BYTES.
NVMEOF_BACKEND="nvmeof:ip=${ERNIC_PEER_IP},size=1024M,bs=4096,ns=2,size=64M,bs=512,ns=3,kv=1,size=64M,keys=4096"
NVMEOF_FS=1:4096:1073741824
NVMEOF_RAW=2:512:67108864
NVMEOF_KV_NSID=3
# The s3 store answers HTTP on this port of ERNIC_PEER_IP and holds this
# bucket; .ci/bench/envs/gha-kvm-vm1-s3.toml names the two as well. Unlike the
# nvmeof target it answers ARP, so the guest needs no neighbour entry.
S3_PORT=9000
S3_BUCKET=nixl
S3_BACKEND="s3:ip=${ERNIC_PEER_IP},size=256M,bucket=${S3_BUCKET}"

# The SPDK lanes: the serial number the lane's overlay gives the controller
# SPDK serves. vm1-pcie has two block namespaces, nsid 1 for the file system
# and nsid 2 the raw device; vm1-pcie-kv has one Key Value namespace.
SPDK_SERIAL=""
SPDK_FS_NSID=1
SPDK_RAW_NSID=2
# Whom the launcher of an integration build runs nixlbench as.
BUNDLE_AS=user

# The fleet layers of a lane over the rocm-golden.xml of the pinned qemu-tool,
# lowest first: the images every lane shares, then the lane's shape.
COMMON_OVERLAY=.ci/rocjitsu/fleet-overlay-common.xml
case "$LANE" in
  bench-container)
    OVERLAYS=()
    GUESTS=()
    ERNIC_BACKEND=""
    ;;
  vm1-local)
    OVERLAYS=("$COMMON_OVERLAY" .ci/rocjitsu/fleet-overlay-bench-local.xml)
    GUESTS=(guest)
    ERNIC_BACKEND=mesh
    ;;
  vm2-net)
    OVERLAYS=("$COMMON_OVERLAY" .ci/rocjitsu/fleet-overlay-bench-net.xml)
    GUESTS=(guest1 guest2)
    ERNIC_BACKEND=mesh
    ;;
  vm1-loop)
    OVERLAYS=("$COMMON_OVERLAY" .ci/rocjitsu/fleet-overlay-backends.xml)
    GUESTS=(guest)
    ERNIC_BACKEND=loopback
    ;;
  vm1-fabric)
    OVERLAYS=("$COMMON_OVERLAY" .ci/rocjitsu/fleet-overlay-backends.xml)
    GUESTS=(guest)
    ERNIC_BACKEND=$NVMEOF_BACKEND
    ;;
  vm1-s3 | vm1-s3-rdma)
    OVERLAYS=("$COMMON_OVERLAY" .ci/rocjitsu/fleet-overlay-backends.xml)
    GUESTS=(guest)
    ERNIC_BACKEND=$S3_BACKEND
    ;;
  vm1-fabric-kv)
    # The stack and the target of vm1-fabric; the lane uses its Key Value
    # namespace alone, as root, for the reason given at vm1-pcie-kv.
    OVERLAYS=("$COMMON_OVERLAY" .ci/rocjitsu/fleet-overlay-backends.xml)
    GUESTS=(guest)
    ERNIC_BACKEND=$NVMEOF_BACKEND
    BUNDLE_AS=root
    ;;
  vm1-pcie)
    OVERLAYS=("$COMMON_OVERLAY" .ci/rocjitsu/fleet-overlay-bench-pcie.xml)
    GUESTS=(guest)
    ERNIC_BACKEND=mesh
    SPDK_SERIAL=NIXL-SPDK-PCIE
    ;;
  vm1-pcie-kv)
    OVERLAYS=("$COMMON_OVERLAY" .ci/rocjitsu/fleet-overlay-nvme-kv.xml)
    GUESTS=(guest)
    ERNIC_BACKEND=mesh
    SPDK_SERIAL=NIXL-SPDK-KV
    # The kernel lets root alone send NVMe commands of the Key Value command
    # set through the generic device.
    BUNDLE_AS=root
    ;;
  *)
    echo "::error::amd_bench_stack.sh has no lane of this name"
    exit 2
    ;;
esac
# Under the directory the action's install step creates for the runner's
# user, and handed to its boot step. The compose project is the stack
# directory's basename.
STACK_ROOT=/var/lib/qemu-tool
STACK_NAME="nixl-bench-${LANE}"
STACK_DIR="${STACK_ROOT}/stacks/${STACK_NAME}"

die() {
  echo "::error title=AMD bench ${LANE}::$1"
  exit 1
}

fabric_lane() {
  [ "$ERNIC_BACKEND" != mesh ] && [ -n "$ERNIC_BACKEND" ]
}

withhold() {
  echo "::warning title=AMD bench ${LANE}::$2; the cases that need '$1' end as skip/env"
  echo "$1" >> "${work}/withhold"
}

env_set() {
  printf '%s=%s\n' "$1" "$2" >> "${work}/env-set"
}

meta_set() {
  printf '%s=%s\n' "$1" "$2" >> "${work}/meta-set"
}

meta_set_int() {
  printf '%s=%s\n' "$1" "$2" >> "${work}/meta-set-int"
}

meta_set_list() {
  printf '%s=%s\n' "$1" "$2" >> "${work}/meta-set-list"
}

# usage: shown VALUE
# A value this script was handed, on one line and starting no workflow command.
shown() {
  printf '%s' "$1" | tr '\n\r' '  ' | sed 's/::/: :/g'
}

# usage: ci SUBCOMMAND [ARG...]
# Runs a subcommand of amd_bench_ci.py that exits 2 when what it was given
# cannot be used. What it printed is left in CI_OUT and, when it fails, its
# reasons in CI_WHY on one line; nothing of it reaches the log as a workflow
# command, so the caller's 'die' is the one error.
ci() {
  local err="${work}/ci-stderr" rc=0
  mkdir -p "$work"
  CI_WHY=""
  CI_OUT=$(python3 "${scripts}/amd_bench_ci.py" "$@" 2> "$err") || rc=$?
  if [ "$rc" -ne 0 ]; then
    cat "$err" >&2
    CI_WHY=$(awk 'NR > 1 { printf "; " } { sub(/^amd_bench_ci\.py: /, ""); printf "%s", $0 }' "$err")
    CI_WHY=${CI_WHY:-amd_bench_ci.py $1 ended with exit status ${rc}}
  fi
  return "$rc"
}

# usage: layer_args OPTION
# Fills LAYER_ARGS with OPTION and the path of each of the lane's overlays.
layer_args() {
  local file
  LAYER_ARGS=()
  for file in "${OVERLAYS[@]}"; do
    LAYER_ARGS+=("$1" "${GITHUB_WORKSPACE}/${file}")
  done
}

# usage: overlay_value ELEMENT
# Leaves in VALUE what the lane's overlays give a fleet element.
overlay_value() {
  layer_args --layer
  ci fleet-value --element "$1" "${LAYER_ARGS[@]}" \
    || die "the lane's overlays (${OVERLAYS[*]}) cannot be read for <$1>: ${CI_WHY}"
  VALUE=$CI_OUT
}

container_of() {
  local found
  found=$(docker ps -aq \
    --filter "label=com.docker.compose.project=${STACK_NAME}" \
    --filter "label=com.docker.compose.service=$1")
  echo "${found%%$'\n'*}"
}

# usage: guest_run GUEST LOG SUBCOMMAND [ARG...]
# Runs a subcommand of amd_bench_guest.sh in a guest, with its output in the
# job log and in LOG under the diagnostics. The arguments reach the guest's
# shell on a command line, so only plain ones are sent.
guest_run() {
  local guest=$1 log=$2 arg rc=0
  shift 2
  for arg in "$@"; do
    if [[ ! "$arg" =~ ^[A-Za-z0-9_.:/,=-]+$ ]]; then
      echo "::error::refusing to send an argument that is not plain to ${guest}"
      return 2
    fi
  done
  ssh -F "$SSH_CONFIG" "$guest" bash -s -- "$@" < "${scripts}/amd_bench_guest.sh" 2>&1 \
    | tee -a "${BENCH_DIAG}/${log}" || rc=${PIPESTATUS[0]}
  return "$rc"
}

# usage: guest_value LOG KEY
# The last KEY=VALUE line a guest script printed, if the value is plain.
guest_value() {
  local value
  value=$(sed -n "s/^$2=//p" "${BENCH_DIAG}/$1" 2>/dev/null | tail -n 1)
  if [[ "$value" =~ ^[A-Za-z0-9_.:/,-]+$ ]]; then echo "$value"; fi
}

runner_state() {
  {
    echo "--- $1"
    id 2>&1 || true
    ls -l /dev/kvm 2>&1 || true
    echo "ImageOS: $(shown "${ImageOS:-unset}"); ImageVersion: $(shown "${ImageVersion:-unset}")"
    df -h / "$STACK_ROOT" 2>&1 || true
    free -m 2>&1 || true
  } | tee -a "${BENCH_DIAG}/runner.txt"
}

# --- before the boot --------------------------------------------------------

# The boot step is handed these as its stack-dir and xml-overlay inputs, so
# the stack, its compose project and the layers are the ones this script
# checks and reads afterwards.
cmd_layers() {
  local file path
  local -a paths=()
  [ "${#GUESTS[@]}" -gt 0 ] || die "the lane ${LANE} boots no guest, so it has no fleet layers"
  [ "${#OVERLAYS[@]}" -ge 2 ] \
    || die "the lane ${LANE} needs ${COMMON_OVERLAY} and an overlay of its own, and has ${#OVERLAYS[@]} layer(s)"
  for file in "${OVERLAYS[@]}"; do
    path="${GITHUB_WORKSPACE}/${file}"
    test -f "$path" || die "${file} is missing"
    path=$(realpath "$path")
    # One path on each line of a multi-line output.
    [[ "$path" != *$'\n'* ]] || die "the path of ${file} has a line break in it"
    paths+=("$path")
  done
  {
    echo "stack-dir=${STACK_DIR}"
    echo "guests=${#GUESTS[@]}"
    echo "layers<<AMD_BENCH_LAYERS_EOF"
    printf '%s\n' "${paths[@]}"
    echo "AMD_BENCH_LAYERS_EOF"
  } | tee -a "${GITHUB_OUTPUT:?}"
}

# The images are pinned in fleet-overlay-common.xml alone; 'fleet-check'
# compares them with what the pinned qemu-tool names and with what was booted.
cmd_pins() {
  [ "${#OVERLAYS[@]}" -gt 0 ] || die "the lane ${LANE} has no fleet overlay"
  [[ "${QEMU_MINIMAL_REF:?}" =~ ^[0-9a-f]{40}$ ]] || die "QEMU_MINIMAL_REF is not a commit"
  mkdir -p "$work" "$BENCH_DIAG"
  layer_args --overlay
  ci fleet-pins "${LAYER_ARGS[@]}" \
    || die "the lane's overlays (${OVERLAYS[*]}) do not pin the four images of the fleet: ${CI_WHY}"
  printf '%s\n' "$CI_OUT" >> "${work}/meta-set"
  meta_set qemu_minimal_ref "$QEMU_MINIMAL_REF"
  meta_set ernic_backend "$ERNIC_BACKEND"
  cat "${work}/meta-set"
  runner_state "before the boot"
}

# The action regenerates only the directory 'qemu' under the stack directory,
# quick-start and its --clean-overlays leave a file of this name alone, and
# compose reads it because it is run there with no -f. It replaces the
# command of the one NIC server and the health check of the mesh. It is
# written before the boot, which would otherwise create the directory.
cmd_override() {
  local count tap
  fabric_lane || die "the lane ${LANE} selects no NIC backend"
  # With a second guest the other NIC server would wait for a mesh manager
  # that is gone; with the TAP the server is started through an entrypoint,
  # which ignores a replaced command.
  overlay_value vm-count
  count=$VALUE
  overlay_value ernic-tap
  tap=$VALUE
  if [ "$count" != 1 ] || [ "$tap" != false ]; then
    die "the lane's overlays (${OVERLAYS[*]}) must set <vm-count>1</vm-count> and <ernic-tap>false</ernic-tap>, and set '${count}' and '${tap}'; the override is not valid for any other stack"
  fi
  mkdir -p "$STACK_DIR" "$BENCH_DIAG"
  cat > "${STACK_DIR}/docker-compose.override.yml" <<EOF
services:
  ernic-1:
    command: ["rocm-ernic", "-s", "${ERNIC_SOCK}", "-b", "${ERNIC_BACKEND}", "-m", "${ERNIC_MAC}", "-S", "${ERNIC_STATS}"]
    healthcheck:
      test: ["CMD", "sh", "-c", "test -S ${ERNIC_SOCK}"]
  # Compose 5.1.3, on the hosted runners, refuses the generated file's
  # "group_add: []" of this service once any second file is merged with it.
  ernic-stats-exporter:
    group_add: !override []
EOF
  cat "${STACK_DIR}/docker-compose.override.yml"
  cp "${STACK_DIR}/docker-compose.override.yml" "${BENCH_DIAG}/"
}

cmd_ernic_image() {
  local ref missing="" word rc=0
  fabric_lane || die "the lane ${LANE} selects no NIC backend"
  overlay_value ernic-ref
  ref=$VALUE
  [ -n "$ref" ] || die "the lane's overlays (${OVERLAYS[*]}) have an empty <ernic-ref>"
  mkdir -p "$BENCH_DIAG"
  # --help is written to stderr.
  docker run --rm "$ref" rocm-ernic --help > "${BENCH_DIAG}/ernic-help.txt" 2>&1 || true
  for word in loopback nvmeof s3; do
    if ! grep -qw -- "$word" "${BENCH_DIAG}/ernic-help.txt"; then missing="${missing} ${word}"; fi
  done
  [ -z "$missing" ] || die "rocm-ernic --help of the pinned image does not list:${missing}"

  # A malformed backend string is refused before the server starts, so a
  # server that is still running when the timeout ends it took the string.
  docker run --rm "$ref" timeout 5 rocm-ernic -s /tmp/probe.sock -b "$ERNIC_BACKEND" -L info \
    > "${BENCH_DIAG}/ernic-dry-run.txt" 2>&1 || rc=$?
  if [ "$rc" -eq 124 ] && grep -qF -- "Backend: ${ERNIC_BACKEND}" "${BENCH_DIAG}/ernic-dry-run.txt"; then
    echo "the pinned image starts with the backend string ${ERNIC_BACKEND}"
  else
    echo "::warning title=AMD bench ${LANE}::a dry run of the pinned NIC server image with the backend string ended with exit status ${rc}: $(tail -n 1 "${BENCH_DIAG}/ernic-dry-run.txt")"
  fi
}

# --- after the boot ---------------------------------------------------------

# usage: image_note SERVICE CONTAINER REF
# A container whose image is not the pinned one is a warning and a note, not
# an error: the generated compose file has been checked for the reference,
# and how compose records an image named by tag and digest is not something a
# lane rests on.
image_note() {
  local service=$1 c=$2 ref=$3 have want text=""
  docker inspect -f "${service}: {{.Config.Image}} {{.Image}}" "$c" || true
  have=$(docker inspect -f '{{.Image}}' "$c" 2>/dev/null) || have=""
  want=$(docker image inspect -f '{{.Id}}' "$ref" 2>/dev/null) || want=""
  if [ -z "$have" ] || [ -z "$want" ]; then
    text="the image of the ${service} container (${have:-not read}) could not be compared with the pinned ${ref} (${want:-not read})"
  elif [ "$have" != "$want" ]; then
    text="the ${service} container runs the image ${have}, but the pinned ${ref} is ${want}"
  fi
  if [ -n "$text" ]; then
    echo "::warning title=AMD bench ${LANE}::${text}"
    echo "$text" >> "${BENCH_DIAG}/notes.txt"
  fi
}

# What the boot step reports against what this script named and pinned. An
# xml-overlay input that reaches the action empty boots qemu-tool's own fleet
# without an error, and a qemu-tool that names other images than the overlay
# pins has moved without it.
cmd_fleet_check() {
  local base file ref service c n i images
  local qemu_ref ernic_ref rocjitsu_ref
  local -a rendered=() expected=()
  mkdir -p "$work" "$BENCH_DIAG"

  printf '%s\n' "${FLEET_XML:-}" > "${BENCH_DIAG}/fleet-layers.txt"
  mapfile -t rendered < <(grep -v '^[[:space:]]*$' "${BENCH_DIAG}/fleet-layers.txt" || true)
  base=${rendered[0]:-}
  if [ "$(basename -- "$base")" != rocm-golden.xml ] || [ ! -f "$base" ]; then
    die "the first fleet layer of the boot is '$(shown "${base:-not set}")', not the rocm-golden.xml of the installed qemu-tool"
  fi
  cp -- "$base" "${BENCH_DIAG}/fleet-base.xml"
  for file in "${OVERLAYS[@]}"; do
    expected+=("$(realpath "${GITHUB_WORKSPACE}/${file}")")
  done
  if [ "${#rendered[@]}" -ne $((${#expected[@]} + 1)) ]; then
    die "the boot rendered $((${#rendered[@]} - 1)) layer(s) over ${base}, but the lane has ${#expected[@]} (${OVERLAYS[*]}); the xml-overlay input of the boot step is not the output of the 'layers' step"
  fi
  for i in "${!expected[@]}"; do
    [ "${rendered[i + 1]}" = "${expected[i]}" ] \
      || die "layer $((i + 2)) of the boot is '$(shown "${rendered[i + 1]}")', but the lane's is ${expected[i]}; the xml-overlay input of the boot step is not the output of the 'layers' step"
  done
  cat "${BENCH_DIAG}/fleet-layers.txt"

  layer_args --overlay
  ci fleet-base-check --base "$base" "${LAYER_ARGS[@]}" \
    || die "${COMMON_OVERLAY} and QEMU_MINIMAL_REF were not moved together: ${CI_WHY}"
  printf '%s\n' "$CI_OUT" | tee "${BENCH_DIAG}/fleet-base-check.txt"

  [ "${VM_COUNT:-}" = "${#GUESTS[@]}" ] \
    || die "the action booted '$(shown "${VM_COUNT:-no}")' guest(s), but the lane ${LANE} has ${#GUESTS[@]}"

  test -f "${STACK_DIR}/docker-compose.yml" \
    || die "the boot left no ${STACK_DIR}/docker-compose.yml"
  overlay_value qemu-ref
  qemu_ref=$VALUE
  overlay_value ernic-ref
  ernic_ref=$VALUE
  overlay_value rocjitsu-ref
  rocjitsu_ref=$VALUE
  images=$(grep -F 'image:' "${STACK_DIR}/docker-compose.yml" | tr -s ' ' | sort -u | tr '\n' ' ' || true)
  for ref in "$qemu_ref" "$ernic_ref" "$rocjitsu_ref"; do
    grep -qF -- "image: \"${ref}\"" "${STACK_DIR}/docker-compose.yml" \
      || die "the generated compose file runs no service from the pinned ${ref}; its images are: ${images}"
  done
  echo "the generated compose file names the three pinned server images"
  # qemu-tool writes this option only for a fleet whose NVMe drives map GPU
  # memory, which its own fleet file asks for and the common overlay turns off.
  if grep -qF -- '--nvme-vram-dev' "${STACK_DIR}/docker-compose.yml"; then
    die "the generated compose file points the NVMe drives at GPU memory, so <vm-nvme-vram>false of ${COMMON_OVERLAY} did not take effect"
  fi

  for n in $(seq "${#GUESTS[@]}"); do
    for service in "qemu-${n}" "ernic-${n}" "rocjitsu-${n}"; do
      c=$(container_of "$service")
      [ -n "$c" ] || die "the compose project ${STACK_NAME} has no ${service} container"
      case "$service" in
        qemu-*) ref=$qemu_ref ;;
        ernic-*) ref=$ernic_ref ;;
        *) ref=$rocjitsu_ref ;;
      esac
      image_note "$service" "$c" "$ref"
    done
  done

  runner_state "after the boot"
}

# The SPDK server is the one service of the lane's stack that the common
# overlay does not pin, so its image is held to the lane's own overlay here.
cmd_spdk_check() {
  local ref qemu c serial served huge
  [ -n "$SPDK_SERIAL" ] || die "the lane ${LANE} has no SPDK server"
  mkdir -p "$BENCH_DIAG"
  overlay_value spdk-image
  ref=$VALUE
  [[ "$ref" =~ @sha256:[0-9a-f]{64}$ ]] \
    || die "the lane's overlays (${OVERLAYS[*]}) do not pin <spdk-image> by digest"
  # The server must be built against the libvfio-user QEMU is. A tag that
  # names its libvfio-user says so; one that does not must be of the same
  # build of the CI images as QEMU's, which is what its tag begins with.
  overlay_value qemu-ref
  qemu=$VALUE
  vfu() { printf '%s\n' "${1%@*}" | sed -n 's/.*-\(vfu\.[0-9a-f]*\)$/\1/p'; }
  build() { local tag=${1%@*}; tag=${tag##*:}; printf '%s\n' "${tag%%-*}"; }
  if [ -n "$(vfu "$ref")" ]; then
    [ "$(vfu "$ref")" = "$(vfu "$qemu")" ] \
      || die "the SPDK image is built against libvfio-user '$(vfu "$ref")' and QEMU against '$(vfu "$qemu")'"
  elif [ -z "$(build "$ref")" ] || [ "$(build "$ref")" != "$(build "$qemu")" ]; then
    die "the SPDK image is of the build '$(build "$ref")' of the CI images and QEMU of '$(build "$qemu")', and its tag names no libvfio-user"
  fi
  grep -qF -- "image: \"${ref}\"" "${STACK_DIR}/docker-compose.yml" \
    || die "the generated compose file runs no service from the pinned ${ref}"
  serial=$(sed -n 's:.*<serial>\([^<]*\)</serial>.*:\1:p' "${GITHUB_WORKSPACE}/${OVERLAYS[1]}")
  [ "$serial" = "$SPDK_SERIAL" ] \
    || die "${OVERLAYS[1]} gives the SPDK controller the serial number '$(shown "$serial")', but the lane looks for ${SPDK_SERIAL}"
  c=$(container_of spdk-1)
  [ -n "$c" ] || die "the compose project ${STACK_NAME} has no spdk-1 container"
  image_note spdk-1 "$c" "$ref"
  docker logs "$c" > "${BENCH_DIAG}/spdk-1-boot.log" 2>&1 || true
  # For the record: a runner reserves no hugepages, and the server then runs
  # from a fixed pool.
  served=$(sed -n 's/.*\[spdk-vfu\] \(serving .*\)$/\1/p' "${BENCH_DIAG}/spdk-1-boot.log" | tail -n 1)
  huge=$(sed -n 's/.*\[spdk-vfu\] \(hugepages: .*\)$/\1/p' "${BENCH_DIAG}/spdk-1-boot.log" | tail -n 1)
  echo "the SPDK server: ${served:-does not say what it serves}; ${huge:-hugepages: not logged}" \
    | tee -a "${BENCH_DIAG}/notes.txt"
  meta_set spdk_digest "${ref##*@}"
}

# Whether compose replaces "command" and "healthcheck.test" with the
# override's, rather than appending to them, is what a fabric lane rests on.
cmd_compose_merge() {
  local merged="${BENCH_DIAG}/compose-config.json" verdict status detail
  test -f "${STACK_DIR}/docker-compose.yml" || die "the boot generated no compose file"
  if ! qemu-tool compose --stack-dir "$STACK_DIR" config --format json \
      > "$merged" 2> "${BENCH_DIAG}/compose-config.err"; then
    die "docker compose config failed: $(tail -n 1 "${BENCH_DIAG}/compose-config.err")"
  fi
  verdict=$(python3 -I -c '
import json
import sys

merged, backend, mac, sock, stats = sys.argv[1:]
try:
    with open(merged, encoding="utf-8") as f:
        service = json.load(f)["services"]["ernic-1"]
except (OSError, ValueError, KeyError) as e:
    print(f"fail\tcould not read the merged configuration: {e!r}")
    sys.exit(0)
want_command = ["rocm-ernic", "-s", sock, "-b", backend, "-m", mac, "-S", stats]
want_test = ["CMD", "sh", "-c", "test -S " + sock]
command = service.get("command")
entrypoint = service.get("entrypoint")
test = (service.get("healthcheck") or {}).get("test")
wrong = []
if command != want_command:
    wrong.append(f"command is {command}")
if entrypoint:
    wrong.append(f"entrypoint is {entrypoint}")
if test != want_test:
    wrong.append(f"healthcheck.test is {test}")
if wrong:
    print("fail\tcompose did not replace the generated values: " + "; ".join(wrong))
else:
    print("pass\tcommand and healthcheck.test of ernic-1 are those of the override alone, with no entrypoint")
' "$merged" "$ERNIC_BACKEND" "$ERNIC_MAC" "$ERNIC_SOCK" "$ERNIC_STATS") \
    || verdict=$'fail\tcould not compare the merged configuration with the override'
  IFS=$'\t' read -r status detail <<< "$verdict"
  [ "$status" = pass ] || die "$detail"
  echo "$detail"
}

# On what the server reports, not on its arguments.
cmd_backend_check() {
  local c entrypoint
  c=$(container_of ernic-1)
  [ -n "$c" ] || die "the compose project ${STACK_NAME} has no ernic-1 container"
  echo "ernic-1 is $(docker inspect -f '{{.Name}} ({{.State.Status}})' "$c")"
  docker logs "$c" > "${BENCH_DIAG}/ernic-1-boot.log" 2>&1 || true
  if ! grep -qF -- "Backend: ${ERNIC_BACKEND}" "${BENCH_DIAG}/ernic-1-boot.log"; then
    die "the NIC server does not report the requested backend; it reports '$(grep -m 1 -F 'Backend:' "${BENCH_DIAG}/ernic-1-boot.log" || echo nothing)'"
  fi
  # A stack with the TAP starts the server from an entrypoint, and the
  # override's command would be unused arguments to it.
  entrypoint=$(docker inspect -f '{{json .Config.Entrypoint}}' "$c")
  [ "$entrypoint" = null ] \
    || die "the NIC server's container has the entrypoint ${entrypoint}, so the override's command is not what runs"
  # The socket path, the MAC and the statistics path the override hardcodes.
  if ! grep -qF -- "- \"${ERNIC_SOCK}\"" "${STACK_DIR}/docker-compose.yml" \
      || ! grep -qF -- "- \"${ERNIC_MAC}\"" "${STACK_DIR}/docker-compose.yml" \
      || ! grep -qF -- "- \"${ERNIC_STATS}\"" "${STACK_DIR}/docker-compose.yml"; then
    die "the generated compose file does not give ernic-1 the socket ${ERNIC_SOCK}, the MAC ${ERNIC_MAC} and the statistics file ${ERNIC_STATS} that the override hardcodes"
  fi
  echo "the NIC server reports Backend: ${ERNIC_BACKEND}"
}

# The action publishes each guest's SSH port on the runner's loopback and has
# already waited for it; its manifest says where, as whom and with which key.
# The host aliases are the lanes' own, which the env templates name.
cmd_ssh() {
  local guest answered
  local -a aliases=()
  mkdir -p "$work" "$BENCH_DIAG"
  [ -n "${VM_MANIFEST:-}" ] || die "the boot step left no vm-manifest, so the guests cannot be reached"
  printf '%s\n' "$VM_MANIFEST" > "${work}/vm-manifest.json"
  cp "${work}/vm-manifest.json" "${BENCH_DIAG}/"
  for guest in "${GUESTS[@]}"; do aliases+=(--alias "$guest"); done
  ci ssh-config --manifest "${work}/vm-manifest.json" "${aliases[@]}" --out "$SSH_CONFIG" \
    || die "the action's vm-manifest gives the lane's ${#GUESTS[@]} guest(s) no login: ${CI_WHY}"
  printf '%s\n' "$CI_OUT"
  for guest in "${GUESTS[@]}"; do
    env_set "hosts.${guest}.ssh_config" "$SSH_CONFIG"
  done

  for guest in "${GUESTS[@]}"; do
    answered=false
    for _ in $(seq 1 12); do
      if ssh -F "$SSH_CONFIG" "$guest" true 2>/dev/null; then
        answered=true
        break
      fi
      sleep 5
    done
    if [ "$answered" != true ]; then
      ssh -v -F "$SSH_CONFIG" "$guest" true 2>&1 | tail -20 || true
      die "${guest} does not answer SSH with the lane's configuration"
    fi
    echo "${guest} answered SSH"
  done
}

# --- the guests -------------------------------------------------------------

cmd_rocm() {
  local guest
  for guest in "${GUESTS[@]}"; do
    guest_run "$guest" "${guest}-rocm.txt" rocm "${GUEST_ROCM:?}"
  done
}

# All the guests' GPUs are served from one image, so the firmware files are
# generated once.
gpu_firmware() {
  local image="" served n fw="${RUNNER_TEMP}/rocjitsu-firmware"
  for n in $(seq "${#GUESTS[@]}"); do
    served=$(docker ps \
      --filter "label=com.docker.compose.project=${STACK_NAME}" \
      --filter "label=com.docker.compose.service=rocjitsu-${n}" \
      --format '{{.Image}}') || return 1
    if [ -z "$served" ]; then
      echo "the rocjitsu-${n} container is not running, so guest ${n} has no emulated GPU being served"
      return 1
    fi
    if [ -n "$image" ] && [ "$served" != "$image" ]; then
      echo "the guests' GPUs are served from different images (${image} and ${served})"
      return 1
    fi
    image=$served
  done
  echo "generating firmware with ${image}"
  mkdir -p "$fw" || return 1
  # Streamed as a tar: the files are then this user's, and the container is
  # given no directory of the runner.
  docker run --rm --entrypoint /bin/sh "$image" -c \
    'python3 /usr/local/bin/vfio_guest_firmware.py --generation gfx1250 --set gap --output /out && tar -cf - -C /out .' \
    | tar -xf - -C "$fw" || return 1
  ls -l "$fw"
  test -s "$fw/ip_discovery.bin" && test -s "$fw/gc_12_1_0_imu.bin"
}

gpu_load() {
  local guest=$1
  ssh -F "$SSH_CONFIG" "$guest" 'rm -rf /tmp/rocjitsu-firmware && mkdir -p /tmp/rocjitsu-firmware' || return 1
  scp -F "$SSH_CONFIG" "${RUNNER_TEMP}/rocjitsu-firmware"/*.bin "${guest}:/tmp/rocjitsu-firmware/" || return 1
  guest_run "$guest" "${guest}-gpu.txt" gpu
}

cmd_gpu() {
  local problem="" guest limit
  if ! gpu_firmware; then
    problem="the GPU firmware could not be generated"
  else
    for guest in "${GUESTS[@]}"; do
      echo "::group::${guest}"
      if ! gpu_load "$guest"; then
        problem="${problem:+${problem}; }amdgpu did not bind the emulated GPU in ${guest}"
      fi
      echo "::endgroup::"
    done
  fi
  if [ -n "$problem" ]; then
    withhold gpu "$problem"
    return 0
  fi
  limit=$(guest_value "${GUESTS[0]}-gpu.txt" GPU_VRAM_LIMIT)
  if [[ "$limit" =~ ^[0-9]+$ ]]; then meta_set_int gpu_vram_limit "$limit"; fi
}

# The guest's kernel allows peer-to-peer DMA across a host bridge only on an
# AMD CPU of family 23 (Zen) or later, and a transfer between GPU memory and
# the NIC or an NVMe drive is one. This records what each guest shows, and
# 'amd_bench_ci.py guest-cpu' states it and warns. No case is skipped and
# nothing is withheld for it.
cmd_facts() {
  set +e
  local guest
  mkdir -p "$BENCH_DIAG"
  {
    # The first processor of the runner.
    sed '/^$/q' /proc/cpuinfo
    echo "processors: $(grep -c '^processor' /proc/cpuinfo)"
    lscpu 2>&1
  } > "${BENCH_DIAG}/runner-cpu.txt"
  for guest in "${GUESTS[@]}"; do
    echo "::group::${guest}"
    # Before any case: a guest that logs every refused request has lost its
    # boot messages by the end of the lane.
    ssh -F "$SSH_CONFIG" "$guest" 'sudo -n dmesg' > "${BENCH_DIAG}/${guest}-dmesg-start.txt" 2>&1
    guest_run "$guest" "${guest}-facts.txt" facts
    echo "::endgroup::"
    python3 "${scripts}/amd_bench_ci.py" guest-cpu --lane "$LANE" --guest "$guest" \
      --facts "${BENCH_DIAG}/${guest}-facts.txt" --notes "${BENCH_DIAG}/notes.txt"
  done
  return 0
}

# The device is the guest's only once a second ssh session has opened it for
# writing, closed it, and still owns it. Anything less withholds 'blkdev'.
raw_device() {
  local log=$1 raw seed access=""
  raw=$(guest_value "$log" RAW_DEV)
  seed=$(guest_value "$log" BLKDEV_SEED)
  if [[ "$raw" =~ ^/dev/nvme[0-9]+n[0-9]+$ ]]; then
    echo "$raw" > "${work}/raw-dev"
    if [ "$seed" = ok ]; then
      guest_run guest blkdev-access.txt blkdev-access "$raw" || true
      access=$(guest_value blkdev-access.txt BLKDEV_ACCESS)
    fi
  fi
  if [ "$access" = ok ]; then
    env_set vars.gusli_blkdev "$raw"
    echo "the raw device is ${raw}"
  else
    withhold blkdev "the raw block device is not usable by the guest account (device '${raw:-none}', seed '${seed:-not run}', access '${access:-not checked}')"
    env_set vars.gusli_blkdev /nonexistent/amd-bench
  fi
}

# usage: bring_nic GUEST MAC ADDRESS; leaves the interface name in IFACE
bring_nic() {
  local guest=$1
  guest_run "$guest" "${guest}-nic.txt" nic "$2" "$3" \
    || die "${guest} has no usable emulated RDMA NIC, so the lane cannot run"
  IFACE=$(guest_value "${guest}-nic.txt" NIC_IFACE)
  [[ "$IFACE" =~ ^[A-Za-z0-9_.-]+$ ]] \
    || die "${guest} did not name its emulated RDMA NIC, so the lane cannot run"
}

# usage: name_rdma GUEST IFACE; succeeds when the device is ernic0 and ACTIVE
name_rdma() {
  guest_run "$1" "$1-rdma.txt" rdma "$2" || true
  [ "$(guest_value "$1-rdma.txt" RDMA)" = ok ]
}

record_mtu() {
  local mtu
  mtu=$(guest_value "$1-rdma.txt" IB_MTU)
  if [[ "$mtu" =~ ^[0-9]+$ ]]; then
    meta_set_int ib_mtu "$mtu"
  else
    echo "no active MTU was read from the RDMA device, so the run-meta has no ib_mtu" \
      | tee -a "${BENCH_DIAG}/notes.txt"
  fi
}

prepare_local() {
  guest_run guest disks-local.txt disks-local \
    || die "the guest's spare NVMe drives could not be prepared"
  raw_device disks-local.txt
}

# The guests reach each other only through the Ethernet side of their
# emulated RDMA NICs.
prepare_net() {
  local iface1 iface2 rdma=true
  bring_nic guest1 "$ERNIC_MAC_PREFIX" "${ERNIC_SUBNET}.11"
  iface1=$IFACE
  bring_nic guest2 "$ERNIC_MAC_PREFIX" "${ERNIC_SUBNET}.12"
  iface2=$IFACE
  guest_run guest1 guest1-reach.txt reach "${ERNIC_SUBNET}.12" \
    || die "guest1 cannot reach guest2; nothing can be transferred between the guests"
  guest_run guest2 guest2-reach.txt reach "${ERNIC_SUBNET}.11" \
    || die "guest2 cannot reach guest1; nothing can be transferred between the guests"
  # Before any case: a rename under a process that holds the device is not
  # tried.
  name_rdma guest1 "$iface1" || rdma=false
  name_rdma guest2 "$iface2" || rdma=false
  # LIBFABRIC's tcp provider takes the first interface it is offered, and each
  # guest has a second one with the same address in both.
  env_set hosts.guest1.vars.net_iface "$iface1"
  env_set hosts.guest2.vars.net_iface "$iface2"
  if [ "$rdma" = true ]; then
    # The netdev carries tcp and the verbs port carries rc and ud.
    env_set hosts.guest1.vars.ucx_net_devices "${iface1},ernic0:1"
    env_set hosts.guest2.vars.ucx_net_devices "${iface2},ernic0:1"
    record_mtu guest1
  else
    withhold rdma "the RDMA device is not ernic0 and ACTIVE in both guests"
    env_set hosts.guest1.vars.ucx_net_devices "$iface1"
    env_set hosts.guest2.vars.ucx_net_devices "$iface2"
  fi
}

prepare_loop() {
  bring_nic guest "$ERNIC_MAC" "${ERNIC_SUBNET}.11"
  if name_rdma guest "$IFACE"; then
    record_mtu guest
    # For the diagnostics only: it says whether the backend carries anything.
    guest_run guest pingpong.txt pingpong ernic0 "${ERNIC_SUBNET}.11" || true
  else
    withhold rdma "the guest's RDMA device is not ernic0 and ACTIVE"
  fi
}

prepare_pcie() {
  guest_run guest disks-spdk.txt disks-spdk "$SPDK_SERIAL" "$SPDK_FS_NSID" "$SPDK_RAW_NSID" \
    || die "the namespaces of the SPDK controller could not be prepared"
  raw_device disks-spdk.txt
}

prepare_pcie_kv() {
  local node
  guest_run guest kv-spdk.txt kv-spdk "$SPDK_SERIAL" \
    || die "the Key Value namespace of the SPDK controller could not be found"
  node=$(guest_value kv-spdk.txt KV_NODE)
  [[ "$node" =~ ^/dev/ng[0-9]+n[0-9]+$ ]] \
    || die "the guest did not name the Key Value namespace's device"
  env_set vars.kv_dev "$node"
  echo "the Key Value namespace is ${node}"
}

prepare_fabric() {
  bring_nic guest "$ERNIC_MAC" "${ERNIC_SUBNET}.11"
  guest_run guest nvmeof.txt nvmeof "$IFACE" "$ERNIC_PEER_IP" "$NVMEOF_NQN" \
    "$NVMEOF_NEIGH_MAC" "$NVMEOF_FS" "$NVMEOF_RAW" "$NVMEOF_KV_NSID" \
    || die "the NVMe-oF namespaces could not be prepared"
  raw_device nvmeof.txt
}

# The store is reached over the Ethernet side of the emulated NIC. The RDMA
# device is named as in vm1-loop, for the cases that hand the store GPU or host
# memory over RDMA; the HTTP cases need the address alone. A store that does
# not answer, or an aws command that cannot make nixlbench's round trip,
# withholds 's3' and fails nothing.
prepare_s3() {
  bring_nic guest "$ERNIC_MAC" "${ERNIC_SUBNET}.11"
  if name_rdma guest "$IFACE"; then
    record_mtu guest
  else
    withhold rdma "the guest's RDMA device is not ernic0 and ACTIVE"
  fi
  guest_run guest s3.txt s3 "$IFACE" "$ERNIC_PEER_IP" "$S3_PORT" "$S3_BUCKET" "${AWSCLI_VERSION:?}" || true
  if [ "$(guest_value s3.txt S3)" = ok ]; then
    echo "the S3 store answers at ${ERNIC_PEER_IP}:${S3_PORT} and holds the bucket ${S3_BUCKET}"
  else
    withhold s3 "the S3 store of the NIC server is not usable from the guest ($(guest_value s3.txt S3))"
  fi
}

# The connect and the controller are those of prepare_fabric. Nothing is
# formatted or seeded: the two block namespaces are vm1-fabric's.
prepare_fabric_kv() {
  local node
  bring_nic guest "$ERNIC_MAC" "${ERNIC_SUBNET}.11"
  guest_run guest kv-nvmeof.txt kv-nvmeof "$IFACE" "$ERNIC_PEER_IP" "$NVMEOF_NQN" \
    "$NVMEOF_NEIGH_MAC" "$NVMEOF_KV_NSID" \
    || die "the Key Value namespace of the NVMe-oF target could not be found"
  node=$(guest_value kv-nvmeof.txt KV_NODE)
  [[ "$node" =~ ^/dev/ng[0-9]+n[0-9]+$ ]] \
    || die "the guest did not name the Key Value namespace's device"
  env_set vars.kv_dev "$node"
  echo "the Key Value namespace is ${node}"
}

cmd_prepare() {
  case "$LANE" in
    vm1-local) prepare_local ;;
    vm2-net) prepare_net ;;
    vm1-loop) prepare_loop ;;
    vm1-fabric) prepare_fabric ;;
    vm1-fabric-kv) prepare_fabric_kv ;;
    vm1-s3 | vm1-s3-rdma) prepare_s3 ;;
    vm1-pcie) prepare_pcie ;;
    vm1-pcie-kv) prepare_pcie_kv ;;
    *) die "the lane ${LANE} has no guest to prepare" ;;
  esac
}

# What the integration job built, in place of the wheels: its tree, what was
# applied to which base, and the nixlbench that runs go into the run-meta.
install_bundle() {
  local guest sha fields base tree features
  local file="${NIXL_BUNDLE}/integration.json"
  test -x "${NIXL_BUNDLE}/bin/nixlbench" || test -f "${NIXL_BUNDLE}/bin/nixlbench" \
    || die "the integration build has no bin/nixlbench"
  fields=$(python3 -I -c '
import json
import re
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    data = json.load(f)
names = [feature["branch"] for feature in data["features"]]
sha = re.compile(r"[0-9a-f]{40}")
name = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
if not (sha.fullmatch(data["base_sha"]) and sha.fullmatch(data["tree"])):
    sys.exit("base_sha or tree is not a commit or tree id")
if not names or not all(name.fullmatch(item) for item in names):
    sys.exit("a feature is not a branch name")
print(data["base_sha"], data["tree"], ",".join(names))
' "$file") || die "${file} of the integration build cannot be used"
  read -r base tree features <<< "$fields"
  for guest in "${GUESTS[@]}"; do
    echo "::group::${guest}"
    ssh -F "$SSH_CONFIG" "$guest" 'rm -rf amd-bench/bundle && mkdir -p amd-bench/bundle'
    scp -q -r -F "$SSH_CONFIG" "${NIXL_BUNDLE}/bin" "${NIXL_BUNDLE}/lib" "${NIXL_BUNDLE}/deps" \
      "${NIXL_BUNDLE}/rocm-version" "${guest}:amd-bench/bundle/"
    guest_run "$guest" "${guest}-install.txt" install-bundle "${GUEST_ROCM:?}" "$BUNDLE_AS"
    echo "::endgroup::"
  done
  sha=$(guest_value "${GUESTS[0]}-install.txt" BUNDLE_SHA256)
  [[ "$sha" =~ ^[0-9a-f]{64}$ ]] || die "the guest did not report the nixlbench it installed"
  meta_set nixlbench_sha256 "$sha"
  meta_set baseline_sha "$base"
  meta_set merge_tree "$tree"
  meta_set_list features "$features"
  cp "$file" "${BENCH_DIAG}/"
  echo "the integration build: ${features} applied to ${base}, tree ${tree}"
}

cmd_install() {
  local guest
  if [ -n "${NIXL_BUNDLE:-}" ]; then
    install_bundle
    return 0
  fi
  [[ "${PYTHON_VERSION:?}" =~ ^3\.[0-9]+$ ]] || die "python-version must be 3.Y"
  [[ "${UV_VERSION:?}" =~ ^[0-9]+(\.[0-9]+)*$ ]] || die "UV_VERSION is not a version"
  for guest in "${GUESTS[@]}"; do
    echo "::group::${guest}"
    ssh -F "$SSH_CONFIG" "$guest" 'mkdir -p amd-bench/wheels'
    scp -F "$SSH_CONFIG" "${NIXL_WHEEL:?}" "${NIXLBENCH_WHEEL:?}" "${guest}:amd-bench/wheels/"
    guest_run "$guest" "${guest}-install.txt" install "$PYTHON_VERSION" "$UV_VERSION"
    echo "::endgroup::"
  done
}

cmd_preflight() {
  local guest rc
  for guest in "${GUESTS[@]}"; do
    echo "::group::${guest}"
    rc=0
    guest_run "$guest" "${guest}-preflight.txt" preflight amd-bench/venv "${GUEST_ROCM:?}" amd-bench/preflight || rc=$?
    scp -q -r -F "$SSH_CONFIG" "${guest}:amd-bench/preflight" "${BENCH_DIAG}/${guest}-preflight" || true
    echo "::endgroup::"
    [ "$rc" -eq 0 ] || die "nixlbench does not run in ${guest}"
  done
}

# The wheel leaves libfabric and hwloc to the system, and the guests' release
# packages a libfabric that is new enough for its LIBFABRIC plugin. After
# 'preflight', which records how the plugins are loaded.
cmd_libfabric() {
  local guest state problem=""
  for guest in "${GUESTS[@]}"; do
    echo "::group::${guest}"
    guest_run "$guest" "${guest}-libfabric.txt" libfabric amd-bench/venv "${GUEST_ROCM:?}" amd-bench/preflight || true
    scp -q -F "$SSH_CONFIG" "${guest}:amd-bench/preflight/ldd.txt" "${BENCH_DIAG}/${guest}-preflight/ldd.txt" || true
    echo "::endgroup::"
    state=$(guest_value "${guest}-libfabric.txt" LIBFABRIC)
    if [ "$state" != ok ]; then
      problem="${problem:+${problem}; }${guest}: ${state:-no report}"
    fi
  done
  if [ -n "$problem" ]; then
    withhold libfabric "the LIBFABRIC plugin does not resolve libfabric and hwloc (${problem})"
  fi
}

# --- the runner's files -----------------------------------------------------

cmd_render() {
  local line
  local -a env_args=() meta_args=()
  mkdir -p "$work"
  touch "${work}/env-set" "${work}/withhold" "${work}/meta-set" "${work}/meta-set-int" \
    "${work}/meta-set-list"
  while IFS= read -r line; do env_args+=(--set "$line"); done < "${work}/env-set"
  while IFS= read -r line; do env_args+=(--withhold "$line"); done < <(sort -u "${work}/withhold")
  while IFS= read -r line; do meta_args+=(--set "$line"); done < "${work}/meta-set"
  while IFS= read -r line; do meta_args+=(--set-int "$line"); done < "${work}/meta-set-int"
  while IFS= read -r line; do meta_args+=(--set-list "$line"); done < "${work}/meta-set-list"

  python3 "${scripts}/amd_bench_ci.py" env --matrix "${GITHUB_WORKSPACE}/.ci/bench" \
    --lane "$LANE" --out "${work}/env.json" "${env_args[@]}"
  python3 "${scripts}/amd_bench_ci.py" meta --base "${RUN_META:?}" \
    --out "${work}/run-meta.json" \
    --set "bench_run_id=${GITHUB_RUN_ID:?}" \
    --set-int "run_attempt=${GITHUB_RUN_ATTEMPT:?}" \
    --set "rocm_version=${ROCM_VERSION:?}" \
    "${meta_args[@]}"
  mkdir -p "$BENCH_DIAG"
  cp "${work}/env.json" "${work}/run-meta.json" "${BENCH_DIAG}/"
  python3 "${scripts}/amd_bench_run.py" validate --matrix "${GITHUB_WORKSPACE}/.ci/bench" \
    --lane "$LANE" --env "${work}/env.json"
}

# --- after the runner -------------------------------------------------------

cmd_diagnostics() {
  set +e
  local out=$BENCH_DIAG guest n c p2p raw=""
  mkdir -p "$out"
  if [ -s "${work}/raw-dev" ]; then raw=$(cat "${work}/raw-dev"); fi
  if [ -s "$SSH_CONFIG" ]; then
    for guest in "${GUESTS[@]}"; do
      ssh -F "$SSH_CONFIG" "$guest" 'sudo -n dmesg' > "${out}/${guest}-dmesg.txt" 2>&1
      # Counted, without the timestamps: a refusal may be logged for every
      # request, and by then the log holds nothing else.
      p2p=$(grep -ci p2p "${out}/${guest}-dmesg.txt")
      {
        echo "${p2p:-0} line(s) of ${guest}-dmesg.txt mention p2p; the most frequent:"
        grep -i p2p "${out}/${guest}-dmesg.txt" | sed 's/^\[[^]]*\] *//' \
          | sort | uniq -c | sort -rn | head -n 40
      } > "${out}/${guest}-dmesg-p2p.txt"
      if [ "${p2p:-0}" -gt 0 ]; then
        echo "::notice title=AMD bench ${LANE}::the kernel log of ${guest} has ${p2p} line(s) about peer-to-peer DMA at the end of the lane; see ${guest}-dmesg-p2p.txt in the diagnostics"
      fi
      if [[ "$raw" =~ ^/dev/nvme[0-9]+n[0-9]+$ ]]; then
        ssh -F "$SSH_CONFIG" "$guest" bash -s -- state "$raw" \
          < "${scripts}/amd_bench_guest.sh" > "${out}/${guest}-state.txt" 2>&1
      else
        ssh -F "$SSH_CONFIG" "$guest" bash -s -- state \
          < "${scripts}/amd_bench_guest.sh" > "${out}/${guest}-state.txt" 2>&1
      fi
      scp -q -F "$SSH_CONFIG" "${guest}:amd-bench/pip-list.txt" "${out}/${guest}-pip-list.txt"
    done
  fi
  n=0
  for guest in "${GUESTS[@]}"; do
    n=$((n + 1))
    c=$(container_of "ernic-${n}")
    if [ -n "$c" ]; then
      docker exec "$c" cat "/run/ernic-stats/ernic-${n}.stats" > "${out}/ernic-${n}-stats.txt" 2>&1
      docker logs "$c" > "${out}/ernic-${n}.log" 2>&1
      docker stats --no-stream --format 'memory {{.MemUsage}}, CPU {{.CPUPerc}}' "$c" \
        > "${out}/ernic-${n}-usage.txt" 2>&1
    fi
  done
  c=$(container_of spdk-1)
  if [ -n "$c" ]; then
    docker logs "$c" > "${out}/spdk-1.log" 2>&1
    docker stats --no-stream --format 'memory {{.MemUsage}}, CPU {{.CPUPerc}}' "$c" \
      > "${out}/spdk-1-usage.txt" 2>&1
  fi
  if [ -f "${STACK_DIR}/docker-compose.yml" ]; then
    cp "${STACK_DIR}/docker-compose.yml" "$out/"
    cp "${STACK_DIR}/docker-compose.override.yml" "$out/" 2>/dev/null
    # The layers quick-start wrote over the action's: sizes, ports, account.
    cp "${STACK_DIR}"/overlay-*.xml "$out/" 2>/dev/null
    if [ ! -s "${out}/compose-config.json" ]; then
      qemu-tool compose --stack-dir "$STACK_DIR" config --format json \
        > "${out}/compose-config.json" 2> "${out}/compose-config.err"
    fi
    qemu-tool compose --stack-dir "$STACK_DIR" logs --no-color --tail 2000 \
      > "${out}/compose-logs.txt" 2>&1
    # Two guests of four vCPUs oversubscribe a hosted runner, and the NICs'
    # mesh manager drops a node that misses its heartbeat.
    if grep -qi 'failed health check' "${out}/compose-logs.txt"; then
      echo "::warning title=AMD bench ${LANE}::the emulated NICs' mesh manager evicted a node during the run; an RDMA failure in this run may be that and not the wheel"
    fi
  fi
  # The last three are what 'render' makes the first two from: a lane that
  # ended before it still leaves its pins and what it found of the guests.
  cp "${work}/env.json" "${work}/run-meta.json" "${work}/withhold" \
    "${work}/meta-set" "${work}/meta-set-int" "${work}/meta-set-list" "${work}/env-set" \
    "$out/" 2>/dev/null
  runner_state "at the end"
  ls -l "$out"
  return 0
}

cmd_fabric_down() {
  mkdir -p "$BENCH_DIAG"
  if [ -s "$SSH_CONFIG" ]; then
    guest_run guest nvmeof-down.txt nvmeof-down "$NVMEOF_NQN" || true
  fi
}

case "${1:-}" in
  layers) cmd_layers ;;
  pins) cmd_pins ;;
  override) cmd_override ;;
  ernic-image) cmd_ernic_image ;;
  fleet-check) cmd_fleet_check ;;
  compose-merge) cmd_compose_merge ;;
  backend-check) cmd_backend_check ;;
  spdk-check) cmd_spdk_check ;;
  ssh) cmd_ssh ;;
  rocm) cmd_rocm ;;
  gpu) cmd_gpu ;;
  facts) cmd_facts ;;
  prepare) cmd_prepare ;;
  install) cmd_install ;;
  preflight) cmd_preflight ;;
  libfabric) cmd_libfabric ;;
  render) cmd_render ;;
  diagnostics) cmd_diagnostics ;;
  fabric-down) cmd_fabric_down ;;
  *)
    echo "amd_bench_stack.sh: unknown subcommand; they are listed at the top of the script" >&2
    exit 2
    ;;
esac
