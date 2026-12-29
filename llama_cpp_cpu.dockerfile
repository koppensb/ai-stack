FROM ubuntu:26.04 AS llama-source

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

ARG LLAMA_CPP_REF=master
WORKDIR /opt/llama.cpp
RUN git clone --filter=blob:none https://github.com/ggml-org/llama.cpp.git . \
    && git checkout "${LLAMA_CPP_REF}"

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
