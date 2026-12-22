/*
 * SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

#ifndef NIXL_OBJ_PLUGIN_S3_HIPOBJ_RDMA_INTERFACE_H
#define NIXL_OBJ_PLUGIN_S3_HIPOBJ_RDMA_INTERFACE_H

#include <string>
#include <string_view>
#include <cstdint>
#include <functional>
#include "nixl_types.h"

/**
 * Completion callback for an RDMA-accelerated S3 request.
 *
 * Unlike put_object_callback_t, this carries the x-amz-rdma-reply header back
 * to the caller. It has to: an S3 server that does not implement the protocol
 * answers a perfectly valid HTTP 200 with that header set to 501 and an empty
 * body, having moved no data at all. Reporting only the HTTP status would make
 * that case indistinguishable from a transfer that succeeded, and the first
 * symptom would be a buffer full of whatever it held before.
 *
 * @param success   Whether the S3 request itself succeeded
 * @param rdma_reply The x-amz-rdma-reply header value, or empty if absent
 */
using rdma_object_callback_t = std::function<void(bool success, std::string rdma_reply)>;

/**
 * Interface for S3 clients that speak the cuObject/hipObject RDMA protocol:
 * an ordinary S3 request carrying an x-amz-rdma-token header that describes a
 * registered client buffer, to which the server RDMA WRITEs (GET) or from
 * which it RDMA READs (PUT) before answering.
 */
class iHipObjS3RdmaClient {
public:
    virtual ~iHipObjS3RdmaClient() = default;

    /**
     * Asynchronously put an object to S3 by RDMA.
     *
     * The body is empty -- the server pulls the payload out of the buffer the
     * token names.
     *
     * @param key The object key
     * @param data_len Number of bytes the server should read
     * @param offset Offset within the object
     * @param rdma_token Hex-encoded token from hipObjGetRdmaToken()
     * @param callback Invoked on completion
     */
    virtual void
    putObjectRdmaAsync(std::string_view key,
                       size_t data_len,
                       size_t offset,
                       std::string_view rdma_token,
                       rdma_object_callback_t callback) = 0;

    /**
     * Asynchronously get an object from S3 by RDMA.
     *
     * The response body is empty -- the payload arrives in the buffer the
     * token names, before the headers come back.
     *
     * @param key The object key
     * @param data_len Number of bytes to fetch
     * @param offset Offset within the object to start from
     * @param rdma_token Hex-encoded token from hipObjGetRdmaToken()
     * @param callback Invoked on completion
     */
    virtual void
    getObjectRdmaAsync(std::string_view key,
                       size_t data_len,
                       size_t offset,
                       std::string_view rdma_token,
                       rdma_object_callback_t callback) = 0;
};

#endif // NIXL_OBJ_PLUGIN_S3_HIPOBJ_RDMA_INTERFACE_H
