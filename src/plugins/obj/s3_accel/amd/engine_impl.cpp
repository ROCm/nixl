/*
 * SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

#include "engine_impl.h"
#include "client.h"
#include "rdma_interface.h"
#include "common/backend.h"
#include "common/nixl_log.h"
#include <absl/strings/str_format.h>
#include <hipobj/hipobj.h>
#include <algorithm>
#include <chrono>
#include <future>
#include <memory>
#include <cctype>
#include <string>
#include <vector>

#include "obj_engine_registry.h"

namespace {

objAccelEngineRegistrar reg_hipobj(
    "hipobj",
    [](const nixlBackendInitParams *p) { return std::make_unique<S3HipObjEngineImpl>(p); },
    [](const nixlBackendInitParams *p, std::shared_ptr<iS3Client> s3, std::shared_ptr<iS3Client>) {
        return std::make_unique<S3HipObjEngineImpl>(p, std::move(s3));
    });

/**
 * Render a hipObject error for a log line. The HIP error is only meaningful
 * when the failure came from HIP, so it is printed only when set.
 */
std::string
hipObjErrStr(hipObjError_t err) {
    const char *op = hipObjGetErrorString(err.opError);
    if (err.hipError == 0) {
        return op != nullptr ? op : "unknown";
    }
    return absl::StrFormat("%s (hip %d)", op != nullptr ? op : "unknown", err.hipError);
}

/**
 * Release a token minted by hipObjGetRdmaToken(). The library allocated it and
 * only it can free it, so this is the deleter rather than delete[].
 */
struct hipObjTokenDeleter {
    void
    operator()(char *token) const noexcept {
        if (token != nullptr) {
            (void)hipObjPutRdmaToken(token);
        }
    }
};

using hipObjTokenPtr = std::unique_ptr<char, hipObjTokenDeleter>;

/**
 * Validate parameters for prepXfer. Identical in substance to the Dell
 * engine's check: the local side is memory, the remote side is an object.
 */
bool
isValidPrepXferParams(const nixl_xfer_op_t &operation,
                      const nixl_meta_dlist_t &local,
                      const nixl_meta_dlist_t &remote,
                      const std::string &remote_agent,
                      const std::string &local_agent) {
    if (operation != NIXL_WRITE && operation != NIXL_READ) {
        NIXL_ERROR << absl::StrFormat("Invalid operation type: %d", operation);
        return false;
    }

    if (remote_agent != local_agent) {
        NIXL_WARN << absl::StrFormat("Remote agent doesn't match the requesting agent (%s). Got %s",
                                     local_agent,
                                     remote_agent);
    }

    if ((local.getType() != DRAM_SEG) && (local.getType() != VRAM_SEG)) {
        NIXL_ERROR << absl::StrFormat("Local memory type must be VRAM_SEG or DRAM_SEG, got %d",
                                      local.getType());
        return false;
    }

    if (remote.getType() != OBJ_SEG) {
        NIXL_ERROR << absl::StrFormat("Remote memory type must be OBJ_SEG, got %d",
                                      remote.getType());
        return false;
    }

    if (local.descCount() != remote.descCount()) {
        NIXL_ERROR << absl::StrFormat(
            "Local and remote descriptor counts must match. Got %d local, %d remote",
            local.descCount(),
            remote.descCount());
        return false;
    }

    return true;
}

/**
 * One descriptor's worth of transfer: the buffer, where in the object it goes,
 * and the token that names the buffer to the server.
 */
struct hipObjTransferReq {
    uintptr_t addr = 0;
    size_t size = 0;
    size_t offset = 0;
    std::string obj_key;
    hipObjTokenPtr token;
};

/**
 * Backend request handle. Holds the per-descriptor requests, whose tokens it
 * owns, and the futures that bridge the S3 client's callbacks to NIXL's
 * polling interface.
 */
class nixlHipObjBackendReqH : public nixlBackendReqH {
public:
    std::vector<hipObjTransferReq> reqs_;
    std::vector<std::future<nixl_status_t>> statusFutures_;

    nixlHipObjBackendReqH() = default;
    ~nixlHipObjBackendReqH() = default;

    /**
     * First error wins; otherwise NIXL_IN_PROG while any future is pending,
     * and NIXL_SUCCESS once all have completed.
     */
    nixl_status_t
    getOverallStatus() {
        bool has_pending = false;
        auto it = statusFutures_.begin();
        while (it != statusFutures_.end()) {
            if (it->wait_for(std::chrono::seconds(0)) == std::future_status::ready) {
                auto current_status = it->get();
                if (current_status != NIXL_SUCCESS) {
                    statusFutures_.clear();
                    return current_status;
                }
                it = statusFutures_.erase(it);
            } else {
                ++it;
                has_pending = true;
            }
        }
        return has_pending ? NIXL_IN_PROG : NIXL_SUCCESS;
    }
};

/**
 * Metadata for a registered object or memory region.
 */
class nixlHipObjMetadata : public nixlBackendMD {
public:
    /// For object segments.
    nixlHipObjMetadata(nixl_mem_t nixl_mem, uint64_t dev_id, std::string obj_key)
        : nixlBackendMD(true),
          nixlMem(nixl_mem),
          devId(dev_id),
          objKey(std::move(obj_key)),
          localAddr(0),
          localLen(0) {}

    /// For DRAM/VRAM segments.
    nixlHipObjMetadata(nixl_mem_t nixl_mem, uintptr_t addr, size_t len)
        : nixlBackendMD(true),
          nixlMem(nixl_mem),
          devId(0),
          localAddr(addr),
          localLen(len) {}

    ~nixlHipObjMetadata() = default;

    nixl_mem_t nixlMem;
    uint64_t devId;
    std::string objKey;
    uintptr_t localAddr;
    size_t localLen;
};

/**
 * Decide what the server's x-amz-rdma-reply means.
 *
 * An absent header is the awkward case. A server that never saw the token
 * answers a normal 200 with a normal body, having moved nothing by RDMA, and
 * the registered buffer still holds whatever it held before. Treating that as
 * success would report a transfer that did not happen, so it is an error here.
 *
 * @param reply The raw header value, or empty if there was none
 * @return NIXL_SUCCESS, or the error the reply describes
 */
nixl_status_t
statusFromRdmaReply(const std::string &reply) {
    if (reply.empty()) {
        NIXL_ERROR << "S3 response carried no x-amz-rdma-reply header: the server does not "
                      "speak the RDMA object protocol, and no data was transferred by RDMA";
        return NIXL_ERR_BACKEND;
    }

    int http_code = 0;
    const hipObjError_t err = hipObjParseRdmaReply(reply.c_str(), reply.size(), &http_code);
    if (err.opError != hipObjSuccess) {
        // THE TWO SPECS DISAGREE, AND THIS IS THE SEAM.
        //
        // hipObject's docs/interop.rst says the only token-bearing form of
        // x-amz-rdma-reply is "200:<88-hex>", and its parser enforces exactly
        // that -- a status it does not recognise, or a token after any status
        // but 200, is rejected outright rather than reported.
        //
        // rocm-ernic's S3 server answers a ranged GET with "206:<88-hex>",
        // which is the correct HTTP status for a Range request and which
        // hipObject's own public header lists among the codes a reply may
        // carry (200, 204, 206, 501). So a GET that completed perfectly well
        // arrives here as hipObjInvalidValue.
        //
        // Reading the leading status ourselves rather than failing is the
        // right call for a client: the transfer succeeded, the server said so,
        // and the disagreement is about which statuses may be accompanied by a
        // peer token -- which this engine does not use. The token is ignored
        // either way.
        const size_t colon = reply.find(':');
        const std::string_view status(reply.data(),
                                      colon == std::string::npos ? reply.size() : colon);
        if (status.size() != 3 ||
            std::any_of(status.begin(), status.end(), [](char c) { return !isdigit(c); })) {
            NIXL_ERROR << "Could not parse x-amz-rdma-reply '" << reply
                       << "': " << hipObjErrStr(err);
            return NIXL_ERR_BACKEND;
        }
        http_code = std::stoi(std::string(status));
        NIXL_DEBUG << "hipObjParseRdmaReply rejected '" << reply << "'; read status " << http_code
                   << " directly";
    }

    if (http_code == HIPOBJ_RDMA_REPLY_NOT_IMPLEMENTED) {
        NIXL_ERROR << "Server declined RDMA (x-amz-rdma-reply 501) and fell back to HTTP, which "
                      "this engine cannot consume: no data reached the registered buffer";
        return NIXL_ERR_BACKEND;
    }

    // 200, 204 and 206 all mean the server completed the RDMA side.
    if (http_code != 200 && http_code != 204 && http_code != 206) {
        NIXL_ERROR << "Server reported x-amz-rdma-reply " << http_code;
        return NIXL_ERR_BACKEND;
    }

    return NIXL_SUCCESS;
}

} // namespace

S3HipObjEngineImpl::S3HipObjEngineImpl(const nixlBackendInitParams *init_params)
    : S3AccelObjEngineImpl(init_params) {
    init(init_params, nullptr);
}

S3HipObjEngineImpl::S3HipObjEngineImpl(const nixlBackendInitParams *init_params,
                                       std::shared_ptr<iS3Client> s3_client)
    : S3AccelObjEngineImpl(init_params, s3_client) {
    init(init_params, std::move(s3_client));
}

void
S3HipObjEngineImpl::init(const nixlBackendInitParams *init_params,
                         std::shared_ptr<iS3Client> s3_client) {
    // An RDMA GET answers with an empty body and delivers the payload out of
    // band, so the SDK's body-checksum validation has nothing to check and
    // fails whenever the server sends checksum headers. The Dell engine
    // disables it for the same reason; RoCEv2's iCRC covers the wire.
    nixl_b_params_t *params_to_use = init_params->customParams;
    nixl_b_params_t local_params;
    if (!init_params->customParams) {
        local_params["resp_checksum"] = "required";
        params_to_use = &local_params;
    } else {
        init_params->customParams->emplace("resp_checksum", "required");
    }

    s3Client_ = s3_client ? std::move(s3_client) :
                            std::make_shared<awsS3HipObjClient>(params_to_use, executor_);

    // gpuDevice -1 lets hipObject pick the NIC closest to the calling thread's
    // current device, which is the right default under nixlbench. nicHint is
    // the escape hatch for a host whose topology lookup cannot choose, and the
    // only way to select a NIC on a host with no GPU at all.
    const int gpu_device = nixl::getBackendParamDefaulted<int>(params_to_use, "hipobj_gpu", -1);
    const std::string nic_hint =
        nixl::getBackendParamDefaulted<std::string>(params_to_use, "hipobj_nic", "");

    hipObjConfig_t config = {};
    config.gpuDevice = gpu_device;
    config.nicHint = nic_hint.empty() ? nullptr : nic_hint.c_str();

    const hipObjError_t err = hipObjInit(&config);
    if (err.opError == hipObjSuccess) {
        ownsHipObjInit_ = true;
        hipObjReady_ = true;
    } else if (err.opError == hipObjAlreadyInitialized) {
        // hipObject is initialised once per process. A second engine in the
        // same process shares it and must not shut it down underneath the
        // first, so it does not take ownership.
        hipObjReady_ = true;
        NIXL_DEBUG << "hipObject was already initialized; sharing it";
    } else {
        NIXL_ERROR << "hipObjInit failed: " << hipObjErrStr(err);
        return;
    }

    NIXL_INFO << "Object storage backend initialized with hipObject S3 RDMA client ("
              << hipObjGetVersionString() << ", gpu=" << gpu_device
              << ", nic=" << (nic_hint.empty() ? "auto" : nic_hint) << ")";
}

S3HipObjEngineImpl::~S3HipObjEngineImpl() {
    if (ownsHipObjInit_) {
        (void)hipObjShutdown();
    }
}

nixl_status_t
S3HipObjEngineImpl::registerMem(const nixlBlobDesc &mem,
                                const nixl_mem_t &nixl_mem,
                                nixlBackendMD *&out) {
    if (!hipObjReady_) {
        NIXL_ERROR << "hipObject is not initialized";
        return NIXL_ERR_BACKEND;
    }

    const auto supported_mems = {OBJ_SEG, DRAM_SEG, VRAM_SEG};
    if (std::find(supported_mems.begin(), supported_mems.end(), nixl_mem) == supported_mems.end()) {
        return NIXL_ERR_NOT_SUPPORTED;
    }

    if (nixl_mem == OBJ_SEG) {
        auto obj_md = std::make_unique<nixlHipObjMetadata>(
            nixl_mem, mem.devId, mem.metaInfo.empty() ? std::to_string(mem.devId) : mem.metaInfo);
        devIdToObjKey_[mem.devId] = obj_md->objKey;
        out = obj_md.release();
        return NIXL_SUCCESS;
    }

    NIXL_DEBUG << absl::StrFormat(
        "registerMem: addr=0x%x, len=%zu, nixl_mem=%d", mem.addr, mem.len, nixl_mem);

    auto mem_md = std::make_unique<nixlHipObjMetadata>(nixl_mem, mem.addr, mem.len);

    // VRAM goes through hipObjBufRegister, which tries dmabuf first and falls
    // back to a host staging buffer when the NIC cannot reach device memory.
    // DRAM has its own entry point and never stages.
    void *ptr = reinterpret_cast<void *>(mem.addr);
    const hipObjError_t err = (nixl_mem == VRAM_SEG) ? hipObjBufRegister(ptr, mem.len) :
                                                       hipObjBufRegisterHost(ptr, mem.len);
    if (err.opError != hipObjSuccess) {
        NIXL_ERROR << "hipObjBufRegister failed for " << mem.len << " bytes: " << hipObjErrStr(err);
        return (err.opError == hipObjSizeTooLarge) ? NIXL_ERR_NOT_SUPPORTED : NIXL_ERR_BACKEND;
    }

    {
        const std::lock_guard<std::mutex> lock(regMutex_);
        registeredBufs_[mem.addr] = {mem.len, nixl_mem};
    }
    out = mem_md.release();
    return NIXL_SUCCESS;
}

nixl_status_t
S3HipObjEngineImpl::deregisterMem(nixlBackendMD *meta) {
    auto *md = static_cast<nixlHipObjMetadata *>(meta);
    if (md == nullptr) {
        return NIXL_SUCCESS;
    }

    std::unique_ptr<nixlHipObjMetadata> owned(md);

    if (md->nixlMem == OBJ_SEG) {
        devIdToObjKey_.erase(md->devId);
        return NIXL_SUCCESS;
    }

    const std::lock_guard<std::mutex> lock(regMutex_);
    const auto root = registeredBufs_.find(md->localAddr);
    if (root != registeredBufs_.end()) {
        const uintptr_t end = root->first + root->second.len;
        for (auto it = derivedBufs_.lower_bound(root->first);
             it != derivedBufs_.end() && it->first < end;) {
            (void)hipObjBufDeregister(reinterpret_cast<void *>(it->first));
            it = derivedBufs_.erase(it);
        }
    }

    const hipObjError_t err = hipObjBufDeregister(reinterpret_cast<void *>(md->localAddr));
    if (err.opError != hipObjSuccess) {
        NIXL_ERROR << "hipObjBufDeregister failed: " << hipObjErrStr(err);
        // The registration is still live, so the metadata must stay valid for
        // the caller to retry with. Hand ownership back.
        owned.release();
        return NIXL_ERR_BACKEND;
    }

    registeredBufs_.erase(md->localAddr);
    return NIXL_SUCCESS;
}

nixl_status_t
S3HipObjEngineImpl::ensureRegistered(uintptr_t addr, size_t len) const {
    const auto root = registeredBufs_.find(addr);
    if (root != registeredBufs_.end()) {
        if (len > root->second.len) {
            NIXL_ERROR << absl::StrFormat(
                "Transfer of %zu bytes exceeds the %zu-byte registration at 0x%x",
                len,
                root->second.len,
                addr);
            return NIXL_ERR_INVALID_PARAM;
        }
        return NIXL_SUCCESS;
    }

    // See limit 1 in the class comment: the token describes the registration's
    // base, so a descriptor that starts inside a buffer needs a registration of
    // exactly its own range.
    auto parent = registeredBufs_.upper_bound(addr);
    if (parent == registeredBufs_.begin()) {
        NIXL_ERROR << absl::StrFormat("0x%x is not inside a registered buffer", addr);
        return NIXL_ERR_INVALID_PARAM;
    }
    --parent;
    if (addr + len > parent->first + parent->second.len) {
        NIXL_ERROR << absl::StrFormat(
            "Transfer of %zu bytes at 0x%x runs past the registered buffer at 0x%x (%zu bytes)",
            len,
            addr,
            parent->first,
            parent->second.len);
        return NIXL_ERR_INVALID_PARAM;
    }

    const auto derived = derivedBufs_.find(addr);
    if (derived != derivedBufs_.end()) {
        if (len <= derived->second.len) {
            return NIXL_SUCCESS;
        }
        const hipObjError_t err = hipObjBufDeregister(reinterpret_cast<void *>(addr));
        if (err.opError != hipObjSuccess) {
            NIXL_ERROR << "hipObjBufDeregister failed: " << hipObjErrStr(err);
            return NIXL_ERR_BACKEND;
        }
        derivedBufs_.erase(derived);
    }

    void *ptr = reinterpret_cast<void *>(addr);
    const nixl_mem_t kind = parent->second.kind;
    const hipObjError_t err =
        (kind == VRAM_SEG) ? hipObjBufRegister(ptr, len) : hipObjBufRegisterHost(ptr, len);
    if (err.opError != hipObjSuccess) {
        NIXL_ERROR << "hipObjBufRegister failed for " << len << " bytes inside a registered "
                   << "buffer: " << hipObjErrStr(err);
        return NIXL_ERR_BACKEND;
    }
    derivedBufs_[addr] = {len, kind};
    return NIXL_SUCCESS;
}

nixl_status_t
S3HipObjEngineImpl::prepXfer(const nixl_xfer_op_t &operation,
                             const nixl_meta_dlist_t &local,
                             const nixl_meta_dlist_t &remote,
                             const std::string &remote_agent,
                             const std::string &local_agent,
                             nixlBackendReqH *&handle,
                             const nixl_opt_b_args_t *opt_args) const {
    if (!hipObjReady_) {
        NIXL_ERROR << "hipObject is not initialized";
        return NIXL_ERR_BACKEND;
    }

    if (!isValidPrepXferParams(operation, local, remote, remote_agent, local_agent)) {
        return NIXL_ERR_INVALID_PARAM;
    }

    auto req_h = std::make_unique<nixlHipObjBackendReqH>();

    for (int i = 0; i < local.descCount(); ++i) {
        hipObjTransferReq req;
        req.addr = local[i].addr;
        req.size = local[i].len;
        req.offset = remote[i].addr;

        const auto obj_key_search = devIdToObjKey_.find(remote[i].devId);
        if (obj_key_search == devIdToObjKey_.end()) {
            NIXL_ERROR << "The object segment key " << remote[i].devId
                       << " is not registered with the backend";
            return NIXL_ERR_INVALID_PARAM;
        }
        req.obj_key = obj_key_search->second;

        {
            const std::lock_guard<std::mutex> lock(regMutex_);
            const nixl_status_t reg_status = ensureRegistered(req.addr, req.size);
            if (reg_status != NIXL_SUCCESS) {
                return reg_status;
            }
        }

        const int op = (operation == NIXL_WRITE) ? HIPOBJ_RDMA_OP_PUT : HIPOBJ_RDMA_OP_GET;
        char *token = nullptr;
        const hipObjError_t err =
            hipObjGetRdmaToken(reinterpret_cast<void *>(req.addr), req.size, op, &token);
        if (err.opError != hipObjSuccess) {
            NIXL_ERROR << "hipObjGetRdmaToken failed: " << hipObjErrStr(err);
            return NIXL_ERR_BACKEND;
        }
        req.token.reset(token);

        req_h->reqs_.push_back(std::move(req));
    }

    handle = req_h.release();
    return NIXL_SUCCESS;
}

nixl_status_t
S3HipObjEngineImpl::postXfer(const nixl_xfer_op_t &operation,
                             const nixl_meta_dlist_t &local,
                             const nixl_meta_dlist_t &remote,
                             const std::string &remote_agent,
                             nixlBackendReqH *&handle,
                             const nixl_opt_b_args_t *opt_args) const {
    if (handle == nullptr) {
        NIXL_ERROR << "transfer request handle is null";
        return NIXL_ERR_INVALID_PARAM;
    }

    auto *req_h = static_cast<nixlHipObjBackendReqH *>(handle);

    auto *rdma_client = dynamic_cast<iHipObjS3RdmaClient *>(s3Client_.get());
    if (rdma_client == nullptr) {
        NIXL_ERROR << "hipObject RDMA operations require an iHipObjS3RdmaClient";
        return NIXL_ERR_BACKEND;
    }

    for (const auto &req : req_h->reqs_) {
        auto status_promise = std::make_shared<std::promise<nixl_status_t>>();
        req_h->statusFutures_.push_back(status_promise->get_future());

        const std::string_view token(req.token.get());

        if (operation == NIXL_WRITE) {
            // When hipObject staged this buffer through host memory, the
            // server will RDMA READ the staging copy, so the device's contents
            // have to be there first. A no-op, reporting success, for a buffer
            // the NIC registered directly.
            const hipObjError_t sync =
                hipObjBufSync(reinterpret_cast<void *>(req.addr), req.size, 0, HIPOBJ_SYNC_TO_HOST);
            if (sync.opError != hipObjSuccess) {
                NIXL_ERROR << "hipObjBufSync to host failed: " << hipObjErrStr(sync);
                status_promise->set_value(NIXL_ERR_BACKEND);
                continue;
            }

            rdma_client->putObjectRdmaAsync(req.obj_key,
                                            req.size,
                                            req.offset,
                                            token,
                                            [status_promise](bool success, std::string reply) {
                                                status_promise->set_value(
                                                    success ? statusFromRdmaReply(reply) :
                                                              NIXL_ERR_BACKEND);
                                            });
        } else {
            // The mirror image: the payload lands in the staging buffer, so it
            // has to be copied up to the device before the transfer can be
            // called complete. Doing it here, inside the completion callback,
            // is what keeps checkXfer()'s NIXL_SUCCESS meaning "the data is
            // where the caller asked for it".
            const uintptr_t addr = req.addr;
            const size_t size = req.size;
            rdma_client->getObjectRdmaAsync(
                req.obj_key,
                req.size,
                req.offset,
                token,
                [status_promise, addr, size](bool success, std::string reply) {
                    if (!success) {
                        status_promise->set_value(NIXL_ERR_BACKEND);
                        return;
                    }
                    const nixl_status_t status = statusFromRdmaReply(reply);
                    if (status != NIXL_SUCCESS) {
                        status_promise->set_value(status);
                        return;
                    }
                    const hipObjError_t sync = hipObjBufSync(
                        reinterpret_cast<void *>(addr), size, 0, HIPOBJ_SYNC_TO_DEVICE);
                    if (sync.opError != hipObjSuccess) {
                        NIXL_ERROR << "hipObjBufSync to device failed: " << hipObjErrStr(sync);
                        status_promise->set_value(NIXL_ERR_BACKEND);
                        return;
                    }
                    status_promise->set_value(NIXL_SUCCESS);
                });
        }
    }

    return NIXL_IN_PROG;
}

nixl_status_t
S3HipObjEngineImpl::checkXfer(nixlBackendReqH *handle) const {
    if (handle == nullptr) {
        NIXL_ERROR << "transfer request handle is null";
        return NIXL_ERR_INVALID_PARAM;
    }
    return static_cast<nixlHipObjBackendReqH *>(handle)->getOverallStatus();
}

nixl_status_t
S3HipObjEngineImpl::releaseReqH(nixlBackendReqH *handle) const {
    if (handle == nullptr) {
        NIXL_ERROR << "transfer request handle is null";
        return NIXL_ERR_INVALID_PARAM;
    }
    delete static_cast<nixlHipObjBackendReqH *>(handle);
    return NIXL_SUCCESS;
}

iS3Client *
S3HipObjEngineImpl::getClient() const {
    return s3Client_.get();
}
