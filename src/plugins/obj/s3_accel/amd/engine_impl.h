/*
 * SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

#ifndef NIXL_OBJ_PLUGIN_S3_HIPOBJ_ENGINE_IMPL_H
#define NIXL_OBJ_PLUGIN_S3_HIPOBJ_ENGINE_IMPL_H

#include "s3_accel/engine_impl.h"
#include "s3_accel/amd/client.h"
#include <cstdint>
#include <map>
#include <mutex>

/**
 * S3-over-RDMA engine on ROCm, built on hipObject.
 *
 * This is the AMD counterpart of S3DellObsObjEngineImpl, and the shape is the
 * same because the protocol is: register a buffer with the NIC, mint a token
 * that describes it, send an otherwise ordinary S3 request carrying that
 * token, and let the server move the payload by RDMA instead of in the HTTP
 * body. Where Dell's engine calls cuObject and sends x-rdma-info, this one
 * calls hipObject and sends x-amz-rdma-token -- the header cuObject v1.2.0
 * introduced and hipObject speaks on the client side.
 *
 * It is selected with `accelerated=true` and `type=hipobj` in the backend's
 * custom parameters.
 *
 * TWO THINGS WORTH KNOWING, both from hipObject rather than from here:
 *
 * 1. A token always describes the base of a registration.
 *    hipObjGetRdmaToken() looks the buffer up by exact pointer and mints the
 *    token for [devPtr, devPtr + size) -- it passes offset 0 internally and
 *    has no parameter for anything else, unlike hipObjGet()/hipObjPut().
 *    A descriptor that starts inside a registration is therefore given a
 *    registration of its own for exactly [addr, addr + len), made in
 *    prepXfer() and kept until the buffer it lies in is deregistered. A
 *    descriptor that does not lie inside any registered buffer is refused.
 *
 * 2. A PUT writes the whole object.  hipObject sends no object offset, and
 *    S3 PutObject has no ranged form, so there is nowhere for one to go. GET
 *    is unaffected: the Range header carries it.
 */
class S3HipObjEngineImpl : public S3AccelObjEngineImpl {
public:
    /**
     * Initialises hipObject and creates the RDMA-capable S3 client.
     *
     * @param init_params Backend initialization parameters
     */
    explicit S3HipObjEngineImpl(const nixlBackendInitParams *init_params);

    /**
     * Constructor that accepts an injected S3 client (for testing).
     *
     * @param init_params Backend initialization parameters
     * @param s3_client Pre-configured S3 client (can be mock for testing)
     */
    S3HipObjEngineImpl(const nixlBackendInitParams *init_params,
                       std::shared_ptr<iS3Client> s3_client);

    ~S3HipObjEngineImpl() override;

    /**
     * Register memory with the backend.
     *
     * OBJ_SEG records the object key. DRAM_SEG and VRAM_SEG are registered
     * with the NIC through hipObjBufRegisterHost() and hipObjBufRegister()
     * respectively; hipObject falls back to a host staging buffer when the
     * device memory cannot be registered directly, which postXfer() then
     * synchronises.
     */
    nixl_status_t
    registerMem(const nixlBlobDesc &mem, const nixl_mem_t &nixl_mem, nixlBackendMD *&out) override;

    /**
     * Deregister memory, releasing the hipObject registration.
     */
    nixl_status_t
    deregisterMem(nixlBackendMD *meta) override;

    /**
     * Prepare a transfer: resolve the object key and mint one RDMA token per
     * descriptor. The tokens live on the request handle and are released with
     * it.
     */
    nixl_status_t
    prepXfer(const nixl_xfer_op_t &operation,
             const nixl_meta_dlist_t &local,
             const nixl_meta_dlist_t &remote,
             const std::string &remote_agent,
             const std::string &local_agent,
             nixlBackendReqH *&handle,
             const nixl_opt_b_args_t *opt_args) const override;

    /**
     * Post the S3 requests that carry the tokens, staging the buffer to host
     * memory first on a write and back to the device on a read when hipObject
     * is staging (a no-op when it is not).
     */
    nixl_status_t
    postXfer(const nixl_xfer_op_t &operation,
             const nixl_meta_dlist_t &local,
             const nixl_meta_dlist_t &remote,
             const std::string &remote_agent,
             nixlBackendReqH *&handle,
             const nixl_opt_b_args_t *opt_args = nullptr) const override;

    nixl_status_t
    checkXfer(nixlBackendReqH *handle) const override;

    nixl_status_t
    releaseReqH(nixlBackendReqH *handle) const override;

    /**
     * VRAM_SEG is the point of this engine: the server RDMAs straight into
     * GPU memory when the NIC can reach it.
     */
    nixl_mem_list_t
    getSupportedMems() const override {
        return {OBJ_SEG, DRAM_SEG, VRAM_SEG};
    }

protected:
    iS3Client *
    getClient() const override;

private:
    /**
     * Bring up hipObject and the RDMA-capable client. Shared by both
     * constructors, which differ only in whether they were handed a client.
     */
    void
    init(const nixlBackendInitParams *init_params, std::shared_ptr<iS3Client> s3_client);

    /// True when this engine called hipObjInit() and must therefore shut it
    /// down. hipObject is initialised once per process, so a second engine in
    /// the same process finds it already up and must leave it that way.
    bool ownsHipObjInit_ = false;
    /// True when hipObject is usable; every entry point checks it, because a
    /// failed init must not look like a working engine.
    bool hipObjReady_ = false;

    struct regionInfo {
        size_t len;
        nixl_mem_t kind;
    };

    /**
     * Make sure [addr, addr + len) is the exact range of a hipObject
     * registration, adding one inside a registered buffer if it is not.
     * The caller holds regMutex_.
     */
    [[nodiscard]] nixl_status_t
    ensureRegistered(uintptr_t addr, size_t len) const;

    /// Registered buffer base address -> its length and kind. What the user
    /// registered.
    mutable std::map<uintptr_t, regionInfo> registeredBufs_;
    /// The registrations made for descriptors that start inside one of the
    /// buffers above; see limit 1.
    mutable std::map<uintptr_t, regionInfo> derivedBufs_;
    mutable std::mutex regMutex_;
};

#endif // NIXL_OBJ_PLUGIN_S3_HIPOBJ_ENGINE_IMPL_H
