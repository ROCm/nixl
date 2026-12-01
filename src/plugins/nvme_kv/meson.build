# SPDX-FileCopyrightText: Copyright (c) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# The values a caller keeps in GPU memory are staged through pinned host
# memory with the CUDA runtime. AMD ROCm/HIP support (rocm_dep, hipify_src) is
# defined once in the root meson.build: on ROCm builds the source is translated
# to HIP with hipify-perl, on CUDA builds it is used verbatim, and with neither
# the plugin takes host memory only.
if rocm_dep.found()
    nvme_kv_backend_src = hipify_src.process('nvme_kv_backend.cpp', extra_args: ['-o'])
else
    nvme_kv_backend_src = files('nvme_kv_backend.cpp')
endif

nvme_kv_sources = [
    nvme_kv_backend_src,
    'nvme_kv_backend.h',
    'nvme_kv_cmd.h',
    'nvme_kv_plugin.cpp',
]

nvme_kv_plugin_deps = [nixl_infra, nixl_common_dep, io_uring_dep]
nvme_kv_compile_flags = []

# The GPU code paths are guarded by HAVE_CUDA; on ROCm the hipified source
# compiles them against HIP.
if rocm_dep.found()
    nvme_kv_plugin_deps += [rocm_dep]
    nvme_kv_compile_flags += ['-DHAVE_CUDA']
elif cuda_dep.found()
    nvme_kv_plugin_deps += [cuda_dep]
    nvme_kv_compile_flags += ['-DHAVE_CUDA']
endif

# Blake2b for convert_key_to_128bit, the hash DOCA_MEMOS uses for the same
# parameter. Without libb2 the plugin builds and refuses that parameter.
if libb2_dep.found()
    nvme_kv_plugin_deps += [libb2_dep]
    nvme_kv_compile_flags += ['-DHAVE_LIBB2']
endif

if 'NVME_KV' in static_plugins
    nvme_kv_backend_lib = static_library('NVME_KV',
        nvme_kv_sources,
        dependencies: nvme_kv_plugin_deps,
        cpp_args: ['-DSTATIC_PLUGIN_NVME_KV'] + nvme_kv_compile_flags,
        include_directories: [nixl_inc_dirs, utils_inc_dirs],
        install: false,
        name_prefix: 'libplugin_')
else
    nvme_kv_backend_lib = shared_library('NVME_KV',
        nvme_kv_sources,
        dependencies: nvme_kv_plugin_deps,
        cpp_args: ['-fPIC'] + nvme_kv_compile_flags,
        include_directories: [nixl_inc_dirs, utils_inc_dirs],
        install: true,
        name_prefix: 'libplugin_',
        install_dir: plugin_install_dir,
        install_rpath: '$ORIGIN/..')
    if get_option('buildtype') == 'debug'
        run_command('sh', '-c',
            'echo "NVME_KV=' + nvme_kv_backend_lib.full_path() + '" >> ' + plugin_build_dir + '/pluginlist',
            check: true
        )
    endif
endif

nvme_kv_backend_interface = declare_dependency(link_with: nvme_kv_backend_lib)
