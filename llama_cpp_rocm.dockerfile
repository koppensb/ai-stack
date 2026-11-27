FROM ubuntu:26.04 AS llama-source

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

ARG LLAMA_CPP_REF=master
ARG LLAMA_CPP_R9700_PATCHES=off
WORKDIR /opt/llama.cpp
# The fork commit contains the ten published patches on their matching upstream base.
RUN case "${LLAMA_CPP_R9700_PATCHES}" in \
      off) git clone --filter=blob:none https://github.com/ggml-org/llama.cpp.git . \
           && git checkout "${LLAMA_CPP_REF}" ;; \
      on) commit=49ab94ba6e0e0745003540ecaa83202cc24ff106 \
          && git init . \
          && git remote add origin https://github.com/TheRealBluesun/llama.cpp.git \
          && git fetch --filter=blob:none origin "$commit" \
          && git checkout --detach "$commit" ;; \
      *) echo 'LLAMA_CPP_R9700_PATCHES must be on or off.' >&2; exit 1 ;; \
    esac

FROM llama-source AS ubuntu-build
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        cmake \
        curl \
        libcurl4-openssl-dev \
        ninja-build \
    && rm -rf /var/lib/apt/lists/*

ENV PATH=/opt/llama.cpp/build/bin:${PATH} \
    LD_LIBRARY_PATH=/opt/llama.cpp/build/bin
WORKDIR /models
VOLUME ["/models"]
EXPOSE 8000
ENTRYPOINT ["llama-server"]
CMD ["--host", "0.0.0.0", "--port", "8000"]

# Build on the inference host so native CPU flags match its exposed instruction set.
FROM ubuntu-build AS cpu
ENV LLAMA_CPP_BUILD_DEVICE=cpu
RUN apt-get update \
    && apt-get install -y --no-install-recommends libopenblas-dev \
    && rm -rf /var/lib/apt/lists/*
RUN cd /opt/llama.cpp \
    && cmake -S . -B build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DGGML_HIP=OFF \
        -DGGML_NATIVE=ON \
        -DGGML_BLAS=ON \
        -DGGML_BLAS_VENDOR=OpenBLAS \
        -DLLAMA_CURL=ON \
        -DLLAMA_BUILD_TESTS=OFF \
        -DLLAMA_BUILD_APP=ON \
        -DLLAMA_BUILD_TOOLS=ON \
        -DLLAMA_BUILD_EXAMPLES=OFF \
    && cmake --build build --config Release --parallel "$(nproc)" \
    && build/bin/llama download --help >/dev/null \
    && build/bin/llama-server --list-devices >/dev/null

# Compose selects Small by device and GPU backend. Both CPU targets reuse one image.
FROM cpu AS cpu-rocm
FROM cpu AS cpu-vulkan

FROM ubuntu-build AS gpu-vulkan
# Only enumerate hardware via RADV, so a software rasterizer cannot pass the GPU check.
ENV VK_DRIVER_FILES=/usr/share/vulkan/icd.d/radeon_icd.json
RUN apt-get update \
    && apt-get install -y --no-install-recommends glslc libvulkan-dev mesa-vulkan-drivers spirv-headers \
    && rm -rf /var/lib/apt/lists/* \
    && test -s "${VK_DRIVER_FILES}"
RUN cd /opt/llama.cpp \
    && cmake -S . -B build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DGGML_VULKAN=ON \
        -DGGML_NATIVE=OFF \
        -DLLAMA_CURL=ON \
        -DLLAMA_BUILD_TESTS=OFF \
        -DLLAMA_BUILD_APP=ON \
        -DLLAMA_BUILD_TOOLS=ON \
        -DLLAMA_BUILD_EXAMPLES=ON \
    && cmake --build build --config Release --parallel "$(nproc)" \
    && test -x build/bin/llama-server \
    && build/bin/llama download --help >/dev/null

FROM rocm/dev-ubuntu-26.04:latest AS gpu

ARG DEBIAN_FRONTEND=noninteractive

# Override ROCM_GFX_TARGETS to reduce build time and image size for a specific GPU
ARG ROCM_GFX_TARGETS="gfx1201"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        bash \
        cmake \
        curl \
        git \
        libcurl4-openssl-dev \
        libgomp1 \
        ninja-build \
        rsync \
    && rm -rf /var/lib/apt/lists/*

# ROCm ist bereits im Base-Image vorhanden
ENV ROCM_PATH=/opt/rocm \
    PATH=/opt/rocm/bin:${PATH} \
    LD_LIBRARY_PATH=/opt/rocm/lib:${LD_LIBRARY_PATH}

COPY --from=llama-source /opt/llama.cpp /opt/llama.cpp
WORKDIR /opt/llama.cpp

RUN AMDGPU_TARGETS="$(printf '%s' "${ROCM_GFX_TARGETS}" | tr ',' ';')" \
    && HIPCXX="$(hipconfig -l)/clang" HIP_PATH="$(hipconfig -R)" \
       cmake -S . -B build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DGGML_HIP=ON \
        -DGGML_NATIVE=OFF \
        -DAMDGPU_TARGETS="${AMDGPU_TARGETS}" \
        -DLLAMA_CURL=ON \
        -DLLAMA_BUILD_TESTS=OFF \
        -DLLAMA_BUILD_APP=ON \
        -DLLAMA_BUILD_TOOLS=ON \
        -DLLAMA_BUILD_EXAMPLES=ON \
    && cmake --build build --config Release --parallel "$(nproc)" \
    && test -x build/bin/llama \
    && build/bin/llama download --help >/dev/null

ENV PATH=/opt/llama.cpp/build/bin:${PATH} \
    LD_LIBRARY_PATH=/opt/llama.cpp/build/bin:/opt/rocm/lib:${LD_LIBRARY_PATH} \
    HIP_VISIBLE_DEVICES=0

WORKDIR /models
VOLUME ["/models"]

EXPOSE 8000

ENTRYPOINT ["llama-server"]
CMD ["--host", "0.0.0.0", "--port", "8000"]

# Keep the original gpu target and the default Dockerfile output compatible.
FROM gpu AS gpu-rocm
