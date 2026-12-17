# The Qubera render worker: Blender with qubera-render, for Linux servers.
#
#   docker build -t qubera-render .
#   docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD:/work" \
#     qubera-render check scene.blend

FROM ubuntu:24.04

# Blender 5.2 LTS. The checksum is the one Blender publishes next to the download.
ARG BLENDER_VERSION=5.2.6
ARG BLENDER_SHA256=cb46b4a3f2cb033e4a1813d024ca5b184bd8738194e5aca8e6d313cd8a4cde4e

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl xz-utils python3 \
      libx11-6 libxi6 libxxf86vm1 libxfixes3 libxrender1 libxkbcommon0 \
      libsm6 libice6 libgl1 libegl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    series="${BLENDER_VERSION%.*}"; \
    file="blender-${BLENDER_VERSION}-linux-x64.tar.xz"; \
    for base in https://download.blender.org/release \
                https://mirrors.ocf.berkeley.edu/blender/release \
                https://mirror.clarkson.edu/blender/release; do \
      if curl -fsSL --retry 3 -o "/tmp/$file" "$base/Blender$series/$file" \
         && echo "$BLENDER_SHA256  /tmp/$file" | sha256sum -c -; then break; fi; \
      rm -f "/tmp/$file"; \
    done; \
    test -f "/tmp/$file"; \
    mkdir -p /opt/blender; \
    tar -xJf "/tmp/$file" -C /opt/blender --strip-components=1; \
    rm "/tmp/$file"; \
    ln -s /opt/blender/blender /usr/local/bin/blender

COPY qubera_render /opt/qubera-render/qubera_render
COPY examples /opt/qubera-render/examples
COPY tests /opt/qubera-render/tests
RUN printf '#!/bin/sh\nexec python3 -m qubera_render "$@"\n' > /usr/local/bin/qubera-render \
 && chmod +x /usr/local/bin/qubera-render

# The last line is for `docker run --gpus all`: the parts of the NVIDIA driver that Cycles needs.
ENV PYTHONPATH=/opt/qubera-render \
    BLENDER=/opt/blender/blender \
    NVIDIA_DRIVER_CAPABILITIES=compute,graphics,utility

RUN useradd --create-home --uid 10001 render
USER render
WORKDIR /work

ENTRYPOINT ["qubera-render"]
CMD ["--help"]
