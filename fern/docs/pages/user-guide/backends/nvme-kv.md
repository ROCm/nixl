---
title: NVME_KV
description: NVME_KV backend for key-value transfers between DRAM or VRAM and any NVMe Key Value namespace, with no vendor SDK.
---

## Overview

The NVME_KV backend stores and retrieves values on an NVMe Key Value namespace through the kernel's NVMe driver. Each `OBJ_SEG` descriptor names one key, and each transfer moves one whole value between that key and a `DRAM_SEG` or `VRAM_SEG` buffer. It keeps the interface of the [DOCA_MEMOS](/nixl/user-guide/backend-selection/doca-memos) backend and needs no vendor library.

| Property | Value |
|----------|-------|
| **Transfer Type** | DRAM ↔ Object, VRAM ↔ Object |
| **Technology** | NVMe Key Value Command Set over io_uring passthrough |
| **Best For** | Key-value stores on any NVMe KV namespace, local or over a fabric |

## Installation

### Prerequisites

- **Linux** -- 5.19 or later, for io_uring NVMe passthrough.
- **liburing** -- 2.2 or later.
- **An NVMe Key Value namespace** -- Linux attaches one without a block device; the plugin opens its generic device, `/dev/ngXnY`.
- **libb2** -- Optional. Blake2 hashing for the `convert_key_to_128bit` key mode.
- **A GPU runtime** -- Optional. CUDA or ROCm, for values in `VRAM_SEG`.

The plugin is built when liburing 2.2 or later is found. If you enabled it explicitly with `-Denable_plugins=NVME_KV` and it is missing, configuration fails.

## Configuration

Create the backend with parameters passed to `createBackend("NVME_KV", params)`:

| Parameter | Description | Default |
|-----------|-------------|---------|
| `device_name` | Path to the generic device of the Key Value namespace. Required. | None |
| `convert_key_to_128bit` | Hash `metaInfo` strings to 128-bit keys instead of parsing them as hex. Needs libb2. | `false` |
| `queue_depth` | Entries of the io_uring that commands are submitted on | `256` |

```cpp
nixl_b_params_t params = {
    {"device_name", "/dev/ng0n1"},
};
agent.createBackend("NVME_KV", params);
```

The backend refuses a namespace that is not a Key Value one. Key Value Store and Retrieve have the opcodes of Write and Read in the NVM command set, so a Store sent to a block namespace would write blocks.

## Keys

Device keys are at most 16 bytes. The backend derives the key for an `OBJ_SEG` descriptor from its `metaInfo`, by the rules of DOCA_MEMOS:

- **Empty `metaInfo`** -- The raw bytes of `devId` are the key.
- **Default mode** -- `metaInfo` must be a hex string of up to 32 characters, which is decoded into the key. Any other string is rejected at registration.
- **`convert_key_to_128bit=true`** -- Every non-empty `metaInfo` is hashed with unkeyed 16-byte Blake2b. Strings that look like hex are hashed, not decoded.

## Transfers

- **`NIXL_WRITE`** stores the local buffer as the key's value.
- **`NIXL_READ`** retrieves the key's value. The read fails with `NIXL_ERR_NOT_FOUND` if the key is missing and with `NIXL_ERR_BACKEND` if the stored value's length differs from the local buffer length. Read with the same length that was written.
- **`queryMem()`** issues an EXIST per descriptor. A response is set if the key exists and `nullopt` if it doesn't.

A value in `VRAM_SEG` is staged through pinned host memory: NVMe passthrough takes a user address, and a device pointer has no pages to pin. A single value is limited by the controller's maximum data transfer size. The backend does not support notifications.

See the [plugin README](https://github.com/ai-dynamo/nixl/blob/main/src/plugins/nvme_kv/README.md) for the full behavior and how to test against a namespace.
