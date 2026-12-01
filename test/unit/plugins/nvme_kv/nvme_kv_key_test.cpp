/*
 * SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

// What the NVME_KV plugin does without a device: how an OBJ_SEG descriptor
// becomes a key, and how a key and a value are laid out in an NVMe command.

#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#include <gtest/gtest.h>

#include "nvme_kv_backend.h"
#include "nvme_kv_cmd.h"

namespace {

struct resolved {
    bool ok;
    std::vector<uint8_t> key;
};

resolved
resolve(uint64_t dev_id, const std::string &meta_info, bool hash) {
    uint8_t key[nvme_kv::MAX_KEY_LEN] = {};
    uint8_t len = 0;
    const bool ok = nvmeKvEngine::resolveKey(dev_id, meta_info, hash, key, len);
    return {ok, std::vector<uint8_t>(key, key + (ok ? len : 0))};
}

std::vector<uint8_t>
bytes(std::initializer_list<int> values) {
    return std::vector<uint8_t>(values.begin(), values.end());
}

} // namespace

TEST(NvmeKvKeyTest, EmptyMetaInfoUsesTheDeviceIdBytes) {
    const uint64_t dev_id = 0x1122334455667788ULL;
    const auto got = resolve(dev_id, "", false);
    ASSERT_TRUE(got.ok);
    ASSERT_EQ(got.key.size(), sizeof(dev_id));
    EXPECT_EQ(memcmp(got.key.data(), &dev_id, sizeof(dev_id)), 0);
}

TEST(NvmeKvKeyTest, HexMetaInfoIsTheKey) {
    const auto got = resolve(7, "00a1B2ff", false);
    ASSERT_TRUE(got.ok);
    EXPECT_EQ(got.key, bytes({0x00, 0xa1, 0xb2, 0xff}));

    const auto longest = resolve(7, "000102030405060708090a0b0c0d0e0f", false);
    ASSERT_TRUE(longest.ok);
    EXPECT_EQ(longest.key.size(), nvme_kv::MAX_KEY_LEN);
    EXPECT_EQ(longest.key.back(), 0x0f);
}

TEST(NvmeKvKeyTest, MetaInfoThatIsNotAHexKeyIsRefused) {
    EXPECT_FALSE(resolve(7, "abc", false).ok); // half a byte
    EXPECT_FALSE(resolve(7, "zz", false).ok);
    EXPECT_FALSE(resolve(7, "checkpoint-0001", false).ok);
    EXPECT_FALSE(resolve(7, "000102030405060708090a0b0c0d0e0f10", false).ok); // 17 bytes
}

#ifdef HAVE_LIBB2
// Unkeyed Blake2b with a 16-byte digest, which is what the DOCA_MEMOS plugin
// computes for the same parameter: hashlib.blake2b(s, digest_size=16).
TEST(NvmeKvKeyTest, HashedKeyIsBlake2b128OfTheString) {
    const auto got = resolve(7, "nixl", true);
    ASSERT_TRUE(got.ok);
    EXPECT_EQ(got.key,
              bytes({0xc4,
                     0x55,
                     0xb5,
                     0xc6,
                     0x40,
                     0xdc,
                     0xe6,
                     0xf1,
                     0x93,
                     0x5d,
                     0x15,
                     0xe5,
                     0x4d,
                     0x2f,
                     0x49,
                     0xce}));

    const auto longer =
        resolve(7, "a rather long application key that does not fit sixteen bytes", true);
    ASSERT_TRUE(longer.ok);
    EXPECT_EQ(longer.key,
              bytes({0xbe,
                     0x60,
                     0x89,
                     0x1d,
                     0xd0,
                     0x6d,
                     0x68,
                     0x11,
                     0x5a,
                     0x7a,
                     0x43,
                     0x94,
                     0xfd,
                     0xec,
                     0x15,
                     0xbc}));
}

TEST(NvmeKvKeyTest, HashedKeyTakesAStringThatLooksLikeHexAsAString) {
    EXPECT_NE(resolve(7, "00a1b2ff", true).key, resolve(7, "00a1b2ff", false).key);
}
#else
TEST(NvmeKvKeyTest, HashedKeyIsRefusedWithoutLibb2) {
    EXPECT_FALSE(resolve(7, "nixl", true).ok);
}
#endif

TEST(NvmeKvKeyTest, EmptyMetaInfoUsesTheDeviceIdWhenHashingToo) {
    EXPECT_EQ(resolve(42, "", true).key, resolve(42, "", false).key);
}

TEST(NvmeKvCmdTest, KeyIsSplitOverTheCommandWordsTheSpecificationNames) {
    uint8_t key[16];
    for (uint8_t i = 0; i < 16; ++i) {
        key[i] = static_cast<uint8_t>(0xa0 + i);
    }
    struct nvme_uring_cmd cmd = {};
    nvme_kv::setKey(cmd, key, 16);
    EXPECT_EQ(memcmp(&cmd.cdw2, key, 4), 0);
    EXPECT_EQ(memcmp(&cmd.cdw3, key + 4, 4), 0);
    EXPECT_EQ(memcmp(&cmd.cdw14, key + 8, 4), 0);
    EXPECT_EQ(memcmp(&cmd.cdw15, key + 12, 4), 0);
    EXPECT_EQ(cmd.cdw11, 16u);
}

TEST(NvmeKvCmdTest, ShortKeyLeavesTheRestOfTheWordsZero) {
    const uint8_t key[5] = {1, 2, 3, 4, 5};
    struct nvme_uring_cmd cmd = {};
    cmd.cdw14 = cmd.cdw15 = 0xffffffff;
    nvme_kv::setKey(cmd, key, 5);
    const uint8_t want_cdw3[4] = {5, 0, 0, 0};
    EXPECT_EQ(memcmp(&cmd.cdw2, key, 4), 0);
    EXPECT_EQ(memcmp(&cmd.cdw3, want_cdw3, 4), 0);
    EXPECT_EQ(cmd.cdw14, 0u);
    EXPECT_EQ(cmd.cdw15, 0u);
    EXPECT_EQ(cmd.cdw11, 5u);
}

TEST(NvmeKvCmdTest, StoreCarriesTheValueAndItsLength) {
    const uint8_t key[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    char value[4096];
    const auto cmd = nvme_kv::makeDataCmd(nvme_kv::OPC_STORE, 3, key, 8, value, sizeof(value));
    EXPECT_EQ(cmd.opcode, 0x01);
    EXPECT_EQ(cmd.nsid, 3u);
    EXPECT_EQ(cmd.addr, reinterpret_cast<uint64_t>(value));
    EXPECT_EQ(cmd.data_len, sizeof(value));
    EXPECT_EQ(cmd.cdw10, sizeof(value));
    EXPECT_EQ(cmd.cdw11, 8u);
}

TEST(NvmeKvCmdTest, ExistCarriesAKeyAndNoData) {
    const uint8_t key[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    const auto cmd = nvme_kv::makeKeyOnlyCmd(nvme_kv::OPC_EXIST, 3, key, 8);
    EXPECT_EQ(cmd.opcode, 0x14);
    EXPECT_EQ(cmd.nsid, 3u);
    EXPECT_EQ(cmd.addr, 0u);
    EXPECT_EQ(cmd.data_len, 0u);
    EXPECT_EQ(cmd.cdw11, 8u);
}
