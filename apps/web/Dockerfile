# syntax=docker/dockerfile:1

# ---- Development (used by docker-compose.yml) -------------------------------
# Source is bind-mounted; node_modules lives in the image (anonymous volume).
# A production image (static bundle behind a web server/CDN) is planned for M7.
FROM node:24-alpine AS dev
WORKDIR /app
RUN chown node:node /app
USER node
COPY --chown=node:node package.json package-lock.json ./
RUN --mount=type=cache,target=/home/node/.npm,uid=1000,gid=1000 npm ci \
    && sha256sum package-lock.json > node_modules/.lock-sha256
COPY --chown=node:node . .
EXPOSE 5173
# Reinstalls dependencies when package-lock.json changed (see docker-entrypoint.sh).
CMD ["sh", "./docker-entrypoint.sh"]
