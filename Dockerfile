# litsynth in a container (Podman or Docker). Build and run with container/litsynth.sh.
# Logins, keys and the search model live in the volume mounted at /home/litsynth, never in the image.
FROM python:3.13-slim-bookworm

ARG UID=1000
ARG GID=1000
ARG BUILD=unknown

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git libatomic1 tini xauth xvfb \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv

# dependencies as locked, then the program
WORKDIR /opt/litsynth
COPY pyproject.toml uv.lock LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable \
 && /opt/venv/bin/playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/* /root/.cache

# the official model programs, with their own installers, outside the home that the volume covers
RUN export HOME=/opt/cli && mkdir -p "$HOME" \
 && curl -fsSL https://claude.ai/install.sh | bash \
 && curl -fsSL https://chatgpt.com/codex/install.sh | sh \
 && curl -fsSL https://opencode.ai/v2/install | bash \
 && for name in claude codex opencode; do \
      found=$(find "$HOME/.local/bin" "$HOME/.opencode/bin" -maxdepth 1 -name "$name" 2>/dev/null | head -n 1); \
      test -n "$found" || { echo "$name was not installed"; exit 1; }; \
      ln -s "$found" "/usr/local/bin/$name"; \
    done \
 && chmod -R a+rX /opt/cli

RUN groupadd --non-unique --gid "$GID" litsynth \
 && useradd --no-log-init --non-unique --uid "$UID" --gid "$GID" --create-home --home-dir /home/litsynth litsynth \
 && mkdir -p /home/litsynth/.config /home/litsynth/.cache /home/litsynth/.local/share \
 && chown -R "$UID:$GID" /home/litsynth

USER litsynth
# LITSYNTH_NO_SANDBOX: Chromium cannot create its own sandbox inside a container; the container is the boundary
ENV PATH=/opt/venv/bin:$PATH HOME=/home/litsynth LITSYNTH_CONTAINER=1 LITSYNTH_BUILD=$BUILD LITSYNTH_NO_SANDBOX=1 \
    DISABLE_AUTOUPDATER=1 LANG=C.UTF-8 TERM=xterm-256color
WORKDIR /home/litsynth
# tini: a first process that forwards signals and reaps the browser and model programs
ENTRYPOINT ["tini", "--", "litsynth"]
