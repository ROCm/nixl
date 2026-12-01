/*
 * SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

#ifndef NIXL_SRC_PLUGINS_NVME_KV_NVME_KV_CMD_H
#define NIXL_SRC_PLUGINS_NVME_KV_NVME_KV_CMD_H

#include <linux/nvme_ioctl.h>
#include <linux/types.h>
#include <sys/ioctl.h>
#include <cstdint>
#include <cstring>

// io_uring NVMe passthrough came with Linux 5.19. Kernel headers older than
// that, which a build image for old distributions has, lack these two; they
// are the kernel's own definitions, and the interface is fixed. A kernel
// that does not have the command refuses it when the engine starts.
#ifndef NVME_URING_CMD_IO
struct nvme_uring_cmd {
    __u8 opcode;
    __u8 flags;
    __u16 rsvd1;
    __u32 nsid;
    __u32 cdw2;
    __u32 cdw3;
    __u64 metadata;
    __u64 addr;
    __u32 metadata_len;
    __u32 data_len;
    __u32 cdw10;
    __u32 cdw11;
    __u32 cdw12;
    __u32 cdw13;
    __u32 cdw14;
    __u32 cdw15;
    __u32 timeout_ms;
    __u32 rsvd2;
};

#define NVME_URING_CMD_IO _IOWR('N', 0x80, struct nvme_uring_cmd)
#endif

/**
 * The NVMe Key Value command set, as it goes on the wire.
 *
 * This is the whole vendor-independent core of the plugin. The NVM Express Key
 * Value Command Set is a ratified specification, Linux attaches a KV namespace
 * and exposes it for passthrough, and the commands below are therefore the
 * only thing standing between NIXL and any KV device -- no vendor library in
 * the path, which is the difference between this and the DOCA_MEMOS plugin it
 * is modelled on.
 *
 * THE OPCODES OVERLAP WITH THE BLOCK COMMAND SET, AND THAT IS DANGEROUS.
 *
 * Store is 01h and Retrieve is 02h -- the same values as Write and Read in the
 * NVM command set. Sent to an LBA namespace by mistake, a Store does not fail:
 * it executes as a block write and destroys data. The engine therefore refuses
 * to open a namespace whose CSI is not KV (see nvmeKvEngine::openDevice), and
 * nothing here is reachable until that check has passed.
 */
namespace nvme_kv {

/// Store a value under a key. Host-to-device data.
inline constexpr uint8_t OPC_STORE = 0x01;
/// Retrieve a value by key. Device-to-host data.
inline constexpr uint8_t OPC_RETRIEVE = 0x02;
/// List keys from a starting key. Device-to-host data.
inline constexpr uint8_t OPC_LIST = 0x06;
/// Delete a key. No data.
inline constexpr uint8_t OPC_DELETE = 0x10;
/// Test whether a key exists. No data.
inline constexpr uint8_t OPC_EXIST = 0x14;

/// The specification's maximum key length. A key is 1..16 bytes.
inline constexpr uint32_t MAX_KEY_LEN = 16;

/// Command Set Identifier for Key Value. The value Linux reports in
/// "block device for nsid %u not supported (csi %u)" when it attaches one.
inline constexpr uint8_t CSI_KV = 1;

/// Status code the device returns for a key that is not present. Delivered to
/// the caller as the low 11 bits of the NVMe status field.
inline constexpr uint16_t SC_KEY_DOES_NOT_EXIST = 0x87;

/**
 * Place a key into a command's data words.
 *
 * The split is not an invention here -- it is where the specification puts a
 * key, and where SPDK's nvme_kv_cmd_set_key() reads it from:
 *
 *   key[0..7]   -> CDW2, CDW3
 *   key[8..15]  -> CDW14, CDW15
 *   CDW11[07:00] = key length
 *
 * The bytes go in as they are. A key is an opaque octet string, so no byte
 * order applies to it; the CDWs are just where those octets are carried.
 */
inline void
setKey(struct nvme_uring_cmd &cmd, const uint8_t *key, uint8_t key_len) {
    uint8_t lo[8] = {};
    uint8_t hi[8] = {};
    const uint8_t n_lo = key_len < 8 ? key_len : 8;
    memcpy(lo, key, n_lo);
    if (key_len > 8) {
        memcpy(hi, key + 8, static_cast<size_t>(key_len) - 8);
    }
    memcpy(&cmd.cdw2, lo, 4);
    memcpy(&cmd.cdw3, lo + 4, 4);
    memcpy(&cmd.cdw14, hi, 4);
    memcpy(&cmd.cdw15, hi + 4, 4);
    // kl in [07:00], request options in [15:08] -- none of the options
    // (SIKE, SINE, no-compress, TTL) are used here, so the high byte is zero.
    cmd.cdw11 = key_len;
}

/**
 * Build a Store or Retrieve.
 *
 * @param value_len For Store the size of the value; for Retrieve the size of
 *                  the host buffer, which the device will not overrun. A
 *                  Retrieve whose stored value is longer reports the true
 *                  length in the completion result, which the caller compares
 *                  against what it asked for.
 */
inline struct nvme_uring_cmd
makeDataCmd(uint8_t opcode,
            uint32_t nsid,
            const uint8_t *key,
            uint8_t key_len,
            void *value,
            uint32_t value_len) {
    struct nvme_uring_cmd cmd = {};
    cmd.opcode = opcode;
    cmd.nsid = nsid;
    cmd.addr = reinterpret_cast<uint64_t>(value);
    cmd.data_len = value_len;
    cmd.cdw10 = value_len;
    setKey(cmd, key, key_len);
    return cmd;
}

/**
 * Build a Delete or Exist: a key and nothing else.
 */
inline struct nvme_uring_cmd
makeKeyOnlyCmd(uint8_t opcode, uint32_t nsid, const uint8_t *key, uint8_t key_len) {
    struct nvme_uring_cmd cmd = {};
    cmd.opcode = opcode;
    cmd.nsid = nsid;
    setKey(cmd, key, key_len);
    return cmd;
}

} // namespace nvme_kv

#endif // NIXL_SRC_PLUGINS_NVME_KV_NVME_KV_CMD_H
