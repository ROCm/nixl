<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->

# NIXL NVME_KV Plugin

A NIXL backend plugin that stores and retrieves values on an NVMe Key Value namespace with the kernel's own NVMe driver. It needs no vendor library and no particular hardware: any namespace that implements the NVM Express Key Value Command Set and that Linux has attached will do, whether it is local, behind a fabric, or emulated.

## Overview

The plugin sends Key Value commands through io_uring NVMe passthrough (`IORING_OP_URING_CMD` with `NVME_URING_CMD_IO`) on the namespace's generic character device, `/dev/ngXnY`. Each `OBJ_SEG` descriptor names one key, and each transfer moves one whole value between that key and a buffer in host or GPU memory.

Its interface is that of the [DOCA_MEMOS plugin](../doca_memos/README.md): the same key rules, the same meaning for `NIXL_WRITE`, `NIXL_READ` and `queryMem()`, and the same `convert_key_to_128bit` hash. An application written against one can use the other, and two clients of one namespace derive the same keys.

| Property | Value |
|----------|-------|
| **Transfer Type** | DRAM ↔ Object, VRAM ↔ Object |
| **Technology** | NVMe Key Value Command Set over io_uring passthrough |
| **Best For** | Key-value stores on any NVMe KV namespace, with no vendor SDK |

## Requirements

- **Linux** with io_uring NVMe passthrough: 5.19 or later.
- **liburing** 2.2 or later, for `IORING_SETUP_SQE128` and `IORING_SETUP_CQE32`.
- **An NVMe Key Value namespace.** Linux attaches one without a block device and logs `block device for nsid N not supported (csi 1)`; the generic device `/dev/ngXnY` is what the plugin opens. The caller needs read and write access to it.
- **libb2**, optional: Blake2b for `convert_key_to_128bit`. Without it the plugin builds and refuses that parameter.
- **A GPU runtime**, optional: CUDA, or ROCm with `-Drocm_path=`. Without one the plugin takes `DRAM_SEG` values only.

The plugin is built when liburing 2.2 or later is found; with an older one it is skipped, and with `-Denable_plugins=NVME_KV` the configuration fails. It builds against kernel headers older than 5.19, and then needs the newer kernel only to run.

## The namespace must be a Key Value one

Key Value Store is opcode 01h and Retrieve is 02h, the values of Write and Read in the NVM command set. Sent to a block namespace, a Store is not refused: it runs as a write of blocks. The plugin therefore reads the namespace's Command Set Identifier before it sends anything, and the backend does not come up on a namespace that is not Key Value.

`device_name` has no default for the same reason. Find the device by its controller's serial number or NQN in sysfs, not by its index: device names do not follow namespace ids.

## Configuration

Create the backend with parameters passed to `createBackend("NVME_KV", params)`:

| Parameter | Description | Default |
|-----------|-------------|---------|
| `device_name` | Path to the generic device of the Key Value namespace, such as `/dev/ng0n1`. Required. | None |
| `convert_key_to_128bit` | Hash `metaInfo` strings to 128-bit keys instead of parsing them as hex. Needs libb2. | `false` |
| `queue_depth` | Entries of the io_uring the plugin submits commands on | `256` |

```cpp
nixl_b_params_t params = {
    {"device_name", "/dev/ng0n1"},
};
nixlBackendH *backend = nullptr;
agent.createBackend("NVME_KV", params, backend);
```

`createBackend()` fails when `device_name` is empty or cannot be opened, when the namespace is not a Key Value one, when the ring cannot be created, or when `convert_key_to_128bit` is set in a build without libb2.

## Keys

Keys are at most 16 bytes, the limit of the command set. The key of an `OBJ_SEG` descriptor comes from its `metaInfo`:

- **Empty `metaInfo`**: the raw bytes of `devId` are the key.
- **Default mode**: `metaInfo` is a hex string of 2 to 32 characters, decoded into the key. Any other string is refused at registration.
- **`convert_key_to_128bit=true`**: every non-empty `metaInfo` is hashed with unkeyed 16-byte Blake2b, as DOCA_MEMOS does. A string that looks like hex is hashed, not decoded.

## Memory

| Memory | Role |
|--------|------|
| `OBJ_SEG` | Names a key. Registering it resolves the key; nothing is sent to the device. |
| `DRAM_SEG` | A value in host memory. The kernel pins the pages for each command, so there is nothing to register. |
| `VRAM_SEG` | A value in GPU memory, in builds with a GPU runtime. |

A value in GPU memory is staged through host memory. NVMe passthrough hands the kernel a user address to pin, and a device pointer has no pages to pin, so the plugin allocates a pinned host buffer for each `VRAM_SEG` registration. A Store copies device to host before it is submitted, and a Retrieve copies host to device before the transfer is reported complete. The copies are real and show in the timings; what the caller gains is that a device pointer works without arranging the staging itself.

Hugepages are not needed. A single value is limited by the controller's maximum data transfer size (MDTS), which the plugin reads when it opens the namespace; a larger value is refused with `NIXL_ERR_INVALID_PARAM`.

## Transfers

- **`NIXL_WRITE`** stores the local buffer as the key's value.
- **`NIXL_READ`** retrieves the key's value. It fails with `NIXL_ERR_NOT_FOUND` when the key is missing, and with `NIXL_ERR_BACKEND` when the stored value's length differs from the buffer's. Read with the length that was written.
- **`queryMem()`** sends one Exist per descriptor. A response is set when the key exists and `nullopt` when it does not.

One request may carry many descriptors, each a value and its key. The commands are submitted together and complete in any order; `postXfer()` returns `NIXL_IN_PROG` and `checkXfer()` reaps completions without blocking. The first error is what the request reports once every command has answered. The backend does not support notifications.

## Threading

One ring serves the engine. Submission and completion take a lock, so `postXfer()`, `checkXfer()` and `queryMem()` may be called from different threads. The copies of a `VRAM_SEG` value run outside that lock.

## Testing

`nvme_kv_key_test` covers what needs no device: how a descriptor becomes a key, and how keys and values are laid out in a command. `meson test` runs it.

`nixl_nvme_kv_test` needs a Key Value namespace and is installed, not registered as a test:

```bash
nixl_nvme_kv_test /dev/ngXnY [--vram] [--soak N]
```

It stores, queries and retrieves values through the agent API with each kind of key, a batch of keys in one request, a missing key and a buffer of the wrong length, and with `--vram` a value in GPU memory. With `--soak N` it then stores and retrieves four 64 KiB values N more times, with new data each round and the read buffers cleared, so that a transfer reported complete too early shows as a wrong value. It writes keys to the namespace it is given.

A target that serves a Key Value namespace from memory is enough to run it.
