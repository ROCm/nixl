# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

nvme_kv_test_inc = [
    nixl_inc_dirs,
    utils_inc_dirs,
    include_directories('../../../../src/plugins/nvme_kv'),
]

# Needs a Key Value namespace, so it is installed and not registered as a
# test: nixl_nvme_kv_test /dev/ngXnY [--vram] [--soak N]. Its GPU buffers are allocated
# as the plugin's are, with the CUDA runtime, translated to HIP on ROCm.
nvme_kv_test_args = []
nvme_kv_test_deps = [nixl_dep, nixl_infra]
if rocm_dep.found()
    nvme_kv_test_src = hipify_src.process('nixl_nvme_kv_test.cpp', extra_args: ['-o'])
    nvme_kv_test_args += ['-DHAVE_CUDA']
    nvme_kv_test_deps += [rocm_dep]
else
    nvme_kv_test_src = files('nixl_nvme_kv_test.cpp')
    if cuda_dep.found()
        nvme_kv_test_args += ['-DHAVE_CUDA']
        nvme_kv_test_deps += [cuda_dep]
    endif
endif

executable('nixl_nvme_kv_test', nvme_kv_test_src,
           dependencies: nvme_kv_test_deps,
           include_directories: [nixl_inc_dirs, utils_inc_dirs],
           cpp_args: nvme_kv_test_args,
           install: true)

# What needs no device: keys and the layout of commands.
gtest_dep_local = dependency('gtest', main: true, version: '>=1.11.0', required: false)
if not gtest_dep_local.found()
    message('GTest not found, skipping NVME_KV key tests')
    subdir_done()
endif

nvme_kv_key_test_args = []
if libb2_dep.found()
    nvme_kv_key_test_args += ['-DHAVE_LIBB2']
endif

nvme_kv_key_test = executable('nvme_kv_key_test', 'nvme_kv_key_test.cpp',
                              dependencies: [gtest_dep_local, nixl_infra, nixl_common_dep,
                                             io_uring_dep, nvme_kv_backend_interface],
                              include_directories: nvme_kv_test_inc,
                              cpp_args: nvme_kv_key_test_args,
                              install: true)
test('nvme_kv_key_test', nvme_kv_key_test)
