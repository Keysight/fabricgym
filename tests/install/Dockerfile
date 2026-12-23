FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends bash zsh bash-completion git ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv rust-just
RUN useradd --no-create-home --home-dir /home/tester --shell /bin/bash --uid 1000 tester \
 && mkdir -p /home/tester /work && chown tester:tester /home/tester /work
ENV HOME=/home/tester SHELL=/bin/bash LANG=C.UTF-8 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore UV_PYTHON_DOWNLOADS=never
USER tester
WORKDIR /home/tester
