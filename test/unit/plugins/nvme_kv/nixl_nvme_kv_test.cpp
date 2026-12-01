/*
 * SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

// Stores, retrieves and queries values on an NVMe Key Value namespace through
// the NVME_KV plugin. It needs such a namespace, so it is not run by `meson
// test`:
//
//   nixl_nvme_kv_test /dev/ngXnY [--vram] [--soak N]
//
// With --soak it then stores and retrieves N more times, new data each time
// into a cleared buffer, so that a transfer reported complete before the
// device answered shows as a value that is not the one stored.
//
// It writes keys to the namespace it is given and to nothing else. The plugin
// refuses a namespace that is not a Key Value one.

#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <vector>

#ifdef HAVE_CUDA
#include <cuda_runtime.h>
#endif

#include "nixl.h"
#include "nixl_descriptors.h"
#include "nixl_params.h"

namespace {

// The agent the helpers below talk to, which is its own peer.
std::string agent_name = "NvmeKvTester";
const size_t value_len = 4096;
int failures = 0;

void
check(bool ok, const std::string &what) {
    std::cout << (ok ? "PASS " : "FAIL ") << what << std::endl;
    if (!ok) {
        ++failures;
    }
}

std::vector<uint8_t>
pattern(size_t len, uint8_t seed) {
    std::vector<uint8_t> data(len);
    for (size_t i = 0; i < len; ++i) {
        data[i] = static_cast<uint8_t>(seed + i * 7);
    }
    return data;
}

struct keyDesc {
    uint64_t devId;
    std::string metaInfo;
};

/** One transfer of @a values to or from @a keys, waited for. */
nixl_status_t
transfer(nixlAgent &agent,
         nixlBackendH *backend,
         nixl_xfer_op_t op,
         nixl_mem_t mem,
         const std::vector<std::pair<void *, size_t>> &values,
         const std::vector<keyDesc> &keys) {
    nixl_xfer_dlist_t local(mem);
    nixl_xfer_dlist_t remote(OBJ_SEG);
    for (size_t i = 0; i < values.size(); ++i) {
        local.addDesc(
            nixlBasicDesc(reinterpret_cast<uintptr_t>(values[i].first), values[i].second, 0));
        remote.addDesc(nixlBasicDesc(0, values[i].second, keys[i].devId));
    }
    nixl_opt_args_t args;
    args.backends.push_back(backend);
    nixlXferReqH *req = nullptr;
    nixl_status_t status = agent.createXferReq(op, local, remote, agent_name, req, &args);
    if (status != NIXL_SUCCESS) {
        return status;
    }
    status = agent.postXferReq(req);
    while (status == NIXL_IN_PROG) {
        status = agent.getXferStatus(req);
    }
    agent.releaseXferReq(req);
    return status;
}

nixl_status_t
registerKeys(nixlAgent &agent, nixlBackendH *backend, const std::vector<keyDesc> &keys, bool add) {
    nixl_reg_dlist_t list(OBJ_SEG);
    for (const auto &key : keys) {
        list.addDesc(nixlBlobDesc(0, 0, key.devId, key.metaInfo));
    }
    nixl_opt_args_t args;
    args.backends.push_back(backend);
    return add ? agent.registerMem(list, &args) : agent.deregisterMem(list, &args);
}

nixl_status_t
registerValues(nixlAgent &agent,
               nixlBackendH *backend,
               nixl_mem_t mem,
               const std::vector<std::pair<void *, size_t>> &values,
               bool add) {
    nixl_reg_dlist_t list(mem);
    for (const auto &value : values) {
        list.addDesc(nixlBlobDesc(reinterpret_cast<uintptr_t>(value.first), value.second, 0, ""));
    }
    nixl_opt_args_t args;
    args.backends.push_back(backend);
    return add ? agent.registerMem(list, &args) : agent.deregisterMem(list, &args);
}

/** Whether each of @a keys is on the device; empty when the query failed. */
std::vector<bool>
exist(nixlAgent &agent, nixlBackendH *backend, const std::vector<keyDesc> &keys) {
    nixl_reg_dlist_t list(OBJ_SEG);
    for (const auto &key : keys) {
        list.addDesc(nixlBlobDesc(0, 0, key.devId, key.metaInfo));
    }
    nixl_opt_args_t args;
    args.backends.push_back(backend);
    std::vector<nixl_query_resp_t> resp;
    std::vector<bool> found;
    if (agent.queryMem(list, resp, &args) != NIXL_SUCCESS) {
        return found;
    }
    for (const auto &entry : resp) {
        found.push_back(entry.has_value());
    }
    return found;
}

void
testHostValues(nixlAgent &agent, nixlBackendH *backend, const std::string &what, keyDesc key) {
    auto out = pattern(value_len, 0x11);
    std::vector<uint8_t> in(value_len, 0);
    std::vector<uint8_t> big(2 * value_len, 0);
    const std::vector<std::pair<void *, size_t>> values = {
        {out.data(), out.size()}, {in.data(), in.size()}, {big.data(), big.size()}};
    check(registerKeys(agent, backend, {key}, true) == NIXL_SUCCESS, what + ": register the key");
    check(registerValues(agent, backend, DRAM_SEG, values, true) == NIXL_SUCCESS,
          what + ": register the buffers");

    check(transfer(agent, backend, NIXL_WRITE, DRAM_SEG, {values[0]}, {key}) == NIXL_SUCCESS,
          what + ": store");
    const auto found = exist(agent, backend, {key});
    check(found.size() == 1 && found[0], what + ": the key exists");
    check(transfer(agent, backend, NIXL_READ, DRAM_SEG, {values[1]}, {key}) == NIXL_SUCCESS &&
              in == out,
          what + ": retrieve gives the value back");
    // The stored value is shorter than the buffer: reported, not passed off as success.
    check(transfer(agent, backend, NIXL_READ, DRAM_SEG, {values[2]}, {key}) != NIXL_SUCCESS,
          what + ": a retrieve into a buffer of another length fails");

    registerValues(agent, backend, DRAM_SEG, values, false);
    registerKeys(agent, backend, {key}, false);
}

void
testBatch(nixlAgent &agent, nixlBackendH *backend) {
    const size_t count = 8;
    std::vector<std::vector<uint8_t>> out, in;
    std::vector<std::pair<void *, size_t>> out_values, in_values;
    std::vector<keyDesc> keys;
    for (size_t i = 0; i < count; ++i) {
        out.push_back(pattern(value_len, static_cast<uint8_t>(0x40 + i)));
        in.emplace_back(value_len, 0);
    }
    for (size_t i = 0; i < count; ++i) {
        out_values.emplace_back(out[i].data(), value_len);
        in_values.emplace_back(in[i].data(), value_len);
        keys.push_back({2000 + i, ""});
    }
    check(registerKeys(agent, backend, keys, true) == NIXL_SUCCESS &&
              registerValues(agent, backend, DRAM_SEG, out_values, true) == NIXL_SUCCESS &&
              registerValues(agent, backend, DRAM_SEG, in_values, true) == NIXL_SUCCESS,
          "batch: register 8 keys and buffers");
    check(transfer(agent, backend, NIXL_WRITE, DRAM_SEG, out_values, keys) == NIXL_SUCCESS,
          "batch: store 8 values in one request");
    check(transfer(agent, backend, NIXL_READ, DRAM_SEG, in_values, keys) == NIXL_SUCCESS &&
              in == out,
          "batch: retrieve gives the 8 values back, each under its own key");
    registerValues(agent, backend, DRAM_SEG, out_values, false);
    registerValues(agent, backend, DRAM_SEG, in_values, false);
    registerKeys(agent, backend, keys, false);
}

void
testMissingKey(nixlAgent &agent, nixlBackendH *backend) {
    const keyDesc key{0, "00ffee11223344556677889900aabbcc"};
    std::vector<uint8_t> in(value_len, 0);
    const std::vector<std::pair<void *, size_t>> values = {{in.data(), in.size()}};
    registerKeys(agent, backend, {key}, true);
    registerValues(agent, backend, DRAM_SEG, values, true);
    const auto found = exist(agent, backend, {key});
    check(found.size() == 1 && !found[0], "missing key: the query says it is not there");
    check(transfer(agent, backend, NIXL_READ, DRAM_SEG, values, {key}) != NIXL_SUCCESS,
          "missing key: a retrieve fails");
    registerValues(agent, backend, DRAM_SEG, values, false);
    registerKeys(agent, backend, {key}, false);
}

#ifdef HAVE_CUDA
void
testVram(nixlAgent &agent, nixlBackendH *backend) {
    const keyDesc key{0, "76726d5f76616c7565"};
    auto out = pattern(value_len, 0x77);
    std::vector<uint8_t> in(value_len, 0);
    void *dev_out = nullptr;
    void *dev_in = nullptr;
    if (cudaMalloc(&dev_out, value_len) != cudaSuccess ||
        cudaMalloc(&dev_in, value_len) != cudaSuccess ||
        cudaMemcpy(dev_out, out.data(), value_len, cudaMemcpyHostToDevice) != cudaSuccess ||
        cudaMemset(dev_in, 0, value_len) != cudaSuccess ||
        // A fill need not be done when the call returns.
        cudaDeviceSynchronize() != cudaSuccess) {
        check(false, "vram: allocate and fill two buffers on the GPU");
        return;
    }
    const std::vector<std::pair<void *, size_t>> values = {{dev_out, value_len},
                                                           {dev_in, value_len}};
    check(registerKeys(agent, backend, {key}, true) == NIXL_SUCCESS &&
              registerValues(agent, backend, VRAM_SEG, values, true) == NIXL_SUCCESS,
          "vram: register the key and two GPU buffers");
    check(transfer(agent, backend, NIXL_WRITE, VRAM_SEG, {values[0]}, {key}) == NIXL_SUCCESS,
          "vram: store a value from GPU memory");
    const bool read =
        transfer(agent, backend, NIXL_READ, VRAM_SEG, {values[1]}, {key}) == NIXL_SUCCESS;
    const bool copied =
        cudaMemcpy(in.data(), dev_in, value_len, cudaMemcpyDeviceToHost) == cudaSuccess;
    check(read && copied && in == out, "vram: retrieve into GPU memory gives the value back");
    registerValues(agent, backend, VRAM_SEG, values, false);
    registerKeys(agent, backend, {key}, false);
    (void)cudaFree(dev_out);
    (void)cudaFree(dev_in);
}
#endif

/**
 * @a rounds of store, retrieve and compare on four keys, with data that
 * differs every round and a read buffer that is cleared before each retrieve.
 */
void
soak(nixlAgent &agent, nixlBackendH *backend, nixl_mem_t mem, size_t rounds) {
    const size_t count = 4;
    const size_t len = 64 * 1024;
    const std::string what = std::string(mem == VRAM_SEG ? "vram" : "host") + " soak";
    std::vector<std::vector<uint8_t>> out(count, std::vector<uint8_t>(len));
    std::vector<std::vector<uint8_t>> in(count, std::vector<uint8_t>(len));
    std::vector<void *> out_ptr(count), in_ptr(count);
    std::vector<std::pair<void *, size_t>> out_values, in_values;
    std::vector<keyDesc> keys;
    bool ready = true;
    for (size_t i = 0; i < count; ++i) {
        out_ptr[i] = nullptr;
        in_ptr[i] = in[i].data();
#ifdef HAVE_CUDA
        if (mem == VRAM_SEG) {
            ready = ready && cudaMalloc(&out_ptr[i], len) == cudaSuccess &&
                cudaMalloc(&in_ptr[i], len) == cudaSuccess;
        }
#endif
        keys.push_back({3000 + i, ""});
    }
    if (!ready) {
        check(false, what + ": allocate buffers on the GPU");
        return;
    }

    size_t wrong = 0;
    size_t failed = 0;
    bool registered = false;
    for (size_t round = 0; round < rounds && wrong == 0 && failed == 0; ++round) {
        for (size_t i = 0; i < count; ++i) {
            // In place: the buffers are registered once, by address.
            const auto fresh = pattern(len, static_cast<uint8_t>(round * count + i + 1));
            std::copy(fresh.begin(), fresh.end(), out[i].begin());
            // The round number too, so that no two rounds store the same bytes.
            memcpy(out[i].data(), &round, sizeof(round));
            std::fill(in[i].begin(), in[i].end(), 0);
            if (mem == DRAM_SEG) {
                out_ptr[i] = out[i].data();
            }
#ifdef HAVE_CUDA
            if (mem == VRAM_SEG) {
                ready = ready &&
                    cudaMemcpy(out_ptr[i], out[i].data(), len, cudaMemcpyHostToDevice) ==
                        cudaSuccess &&
                    cudaMemset(in_ptr[i], 0, len) == cudaSuccess;
            }
#endif
        }
#ifdef HAVE_CUDA
        // A fill need not be done when the call returns, and one that lands
        // after the retrieve would clear what was retrieved.
        if (mem == VRAM_SEG) {
            ready = ready && cudaDeviceSynchronize() == cudaSuccess;
        }
#endif
        if (!registered) {
            // Host buffers are filled in place, so their addresses are fixed
            // from the first round on.
            for (size_t i = 0; i < count; ++i) {
                out_values.emplace_back(out_ptr[i], len);
                in_values.emplace_back(in_ptr[i], len);
            }
            registered = registerKeys(agent, backend, keys, true) == NIXL_SUCCESS &&
                registerValues(agent, backend, mem, out_values, true) == NIXL_SUCCESS &&
                registerValues(agent, backend, mem, in_values, true) == NIXL_SUCCESS;
            if (!registered) {
                check(false, what + ": register the keys and buffers");
                return;
            }
        }
        if (!ready || transfer(agent, backend, NIXL_WRITE, mem, out_values, keys) != NIXL_SUCCESS ||
            transfer(agent, backend, NIXL_READ, mem, in_values, keys) != NIXL_SUCCESS) {
            ++failed;
            break;
        }
        for (size_t i = 0; i < count; ++i) {
#ifdef HAVE_CUDA
            if (mem == VRAM_SEG &&
                cudaMemcpy(in[i].data(), in_ptr[i], len, cudaMemcpyDeviceToHost) != cudaSuccess) {
                ++failed;
            }
#endif
            if (in[i] != out[i]) {
                const auto at = std::mismatch(in[i].begin(), in[i].end(), out[i].begin());
                std::cout << what << ": round " << round << ", value " << i << " differs first at "
                          << (at.first - in[i].begin()) << ": got " << int(*at.first) << ", stored "
                          << int(*at.second) << std::endl;
                ++wrong;
            }
        }
    }
    check(failed == 0 && wrong == 0,
          what + ": " + std::to_string(rounds) +
              " rounds of 4 values of 64 KiB, each retrieved as "
              "stored (" +
              std::to_string(wrong) + " wrong, " + std::to_string(failed) + " failed)");
    registerValues(agent, backend, mem, out_values, false);
    registerValues(agent, backend, mem, in_values, false);
    registerKeys(agent, backend, keys, false);
#ifdef HAVE_CUDA
    if (mem == VRAM_SEG) {
        for (size_t i = 0; i < count; ++i) {
            (void)cudaFree(out_ptr[i]);
            (void)cudaFree(in_ptr[i]);
        }
    }
#endif
}

} // namespace

int
main(int argc, char **argv) {
    bool vram = false;
    size_t rounds = 0;
    bool usage = argc < 2;
    for (int i = 2; i < argc && !usage; ++i) {
        const std::string arg = argv[i];
        if (arg == "--vram") {
            vram = true;
        } else if (arg == "--soak" && i + 1 < argc) {
            rounds = strtoull(argv[++i], nullptr, 10);
            usage = rounds == 0;
        } else {
            usage = true;
        }
    }
    if (usage) {
        std::cerr << "usage: " << argv[0] << " /dev/ngXnY [--vram] [--soak N]" << std::endl;
        return 2;
    }
    const std::string device = argv[1];

    nixlAgentConfig cfg;
    cfg.useProgThread = false;
    nixlAgent agent(agent_name, cfg);

    // Not a Key Value namespace: the backend must not come up, or a store
    // would be a write of blocks.
    nixlBackendH *refused = nullptr;
    nixl_b_params_t bad = {{"device_name", "/dev/null"}};
    check(agent.createBackend("NVME_KV", bad, refused) != NIXL_SUCCESS,
          "a device that is not a Key Value namespace is refused");

    nixlBackendH *backend = nullptr;
    nixl_b_params_t params = {{"device_name", device}};
    if (agent.createBackend("NVME_KV", params, backend) != NIXL_SUCCESS) {
        std::cerr << "cannot create the NVME_KV backend on " << device << std::endl;
        return 1;
    }

    testHostValues(agent, backend, "hex key", {0, "6e69786c5f6b765f74657374"});
    testHostValues(agent, backend, "device id as the key", {0x1122334455667788ULL, ""});
    testBatch(agent, backend);
    testMissingKey(agent, backend);
    if (vram) {
#ifdef HAVE_CUDA
        testVram(agent, backend);
#else
        check(false, "vram: this build has no GPU runtime");
#endif
    }
    if (rounds > 0) {
        soak(agent, backend, DRAM_SEG, rounds);
#ifdef HAVE_CUDA
        if (vram) {
            soak(agent, backend, VRAM_SEG, rounds);
        }
#endif
    }

    // Any string as the key needs Blake2b, which the plugin has with libb2.
    agent_name = "NvmeKvHashTester";
    nixlAgent hashing(agent_name, cfg);
    nixlBackendH *hashed = nullptr;
    nixl_b_params_t hash_params = {{"device_name", device}, {"convert_key_to_128bit", "true"}};
    if (hashing.createBackend("NVME_KV", hash_params, hashed) == NIXL_SUCCESS) {
        testHostValues(hashing,
                       hashed,
                       "hashed key",
                       {0, "an application key that is longer than sixteen bytes"});
    } else {
        std::cout << "SKIP hashed key: the plugin was built without libb2" << std::endl;
    }

    std::cout << (failures == 0 ? "NVME_KV test passed" : "NVME_KV test FAILED") << std::endl;
    return failures == 0 ? 0 : 1;
}
