FROM node:22-bookworm-slim

ARG CLAUDE_CODE_VERSION=latest
ARG HOST_UID=1000
ARG HOST_GID=1000

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       bubblewrap ca-certificates git jq python3 ripgrep socat \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force

# Use numeric ownership directly: remapping the node account collides when a host UID/GID already exists.
RUN mkdir -p /home/node /opt/koliz \
    && chown -R "$HOST_UID:$HOST_GID" /home/node /opt/koliz

COPY --chown=${HOST_UID}:${HOST_GID} agents /opt/koliz/agents
COPY --chown=${HOST_UID}:${HOST_GID} hooks /opt/koliz/hooks
COPY --chown=${HOST_UID}:${HOST_GID} skills /opt/koliz/skills
COPY --chown=${HOST_UID}:${HOST_GID} docs /opt/koliz/docs
COPY sandbox/container-settings.json /etc/koliz/settings.json
COPY sandbox/entrypoint.sh /usr/local/bin/koliz-entrypoint
COPY sandbox/snapshot.sh /usr/local/bin/koliz-snapshot
RUN chmod 0555 /usr/local/bin/koliz-entrypoint /usr/local/bin/koliz-snapshot

USER ${HOST_UID}:${HOST_GID}
ENV HOME=/home/node \
    CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1
WORKDIR /work
ENTRYPOINT ["/usr/local/bin/koliz-entrypoint"]
CMD []
