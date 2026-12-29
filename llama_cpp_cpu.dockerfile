FROM ubuntu:26.04 AS llama-source

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

ARG LLAMA_CPP_REF=master
WORKDIR /opt/llama.cpp
RUN git clone --filter=blob:none https://github.com/ggml-org/llama.cpp.git . \
    && git checkout "${LLAMA_CPP_REF}"

# Build on the inference host so native CPU flags match its exposed instruction set.
FROM llama-source AS cpu-build
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential cmake curl libcurl4-openssl-dev libopenblas-dev ninja-build \
    && rm -rf /var/lib/apt/lists/*
RUN cmake -S . -B build -G Ninja \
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
    && mkdir /runtime \
    && find build -name '*.so*' -exec cp -P {} /runtime/ \; \
    && cp build/bin/llama build/bin/llama-server /runtime/

FROM ubuntu:26.04 AS cpu
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl libgomp1 libopenblas0-pthread libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=cpu-build /runtime/ /opt/llama.cpp/bin/
ENV PATH=/opt/llama.cpp/bin:${PATH} \
    LD_LIBRARY_PATH=/opt/llama.cpp/bin
# Check both deployment entrypoints with only the runtime libraries installed.
RUN llama download --help >/dev/null \
    && llama-server --no-slots --list-devices >/dev/null
WORKDIR /models
VOLUME ["/models"]
EXPOSE 8000
ENTRYPOINT ["llama-server"]
CMD ["--host", "0.0.0.0", "--port", "8000"]
