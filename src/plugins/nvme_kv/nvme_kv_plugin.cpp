/*
 * SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

#include "backend/backend_plugin.h"
#include "nvme_kv_backend.h"

// Kept in step with nvmeKvEngine::getSupportedMems(). VRAM is staged through
// host memory rather than reached directly; the engine's header says why.
#ifdef HAVE_CUDA
#define NVME_KV_MEM_TYPES {OBJ_SEG, DRAM_SEG, VRAM_SEG}
#else
#define NVME_KV_MEM_TYPES {OBJ_SEG, DRAM_SEG}
#endif

using nvme_kv_plugin_t = nixlBackendPluginCreator<nvmeKvEngine>;

// device_name has no useful default: there is no conventional path for a KV
// namespace, and guessing one risks naming an LBA namespace, where a Store
// would execute as a block Write. Empty, and the engine refuses to start.
static const nixl_b_params_t nvme_kv_params = {
    {"device_name", ""},
    {"convert_key_to_128bit", "false"},
    {"queue_depth", "256"},
};

#ifdef STATIC_PLUGIN_NVME_KV
nixlBackendPlugin *
createStaticNVME_KVPlugin() {
    return nvme_kv_plugin_t::create(
        NIXL_PLUGIN_API_VERSION, "NVME_KV", "0.1.0", nvme_kv_params, NVME_KV_MEM_TYPES);
}
#else
extern "C" NIXL_PLUGIN_EXPORT nixlBackendPlugin *
nixl_plugin_init() {
    return nvme_kv_plugin_t::create(
        NIXL_PLUGIN_API_VERSION, "NVME_KV", "0.1.0", nvme_kv_params, NVME_KV_MEM_TYPES);
}

extern "C" NIXL_PLUGIN_EXPORT void
nixl_plugin_fini() {}
#endif
