FROM node:24.14.0-bookworm-slim AS dependencies

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

FROM node:24.14.0-bookworm-slim AS builder

ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /app/frontend
COPY --from=dependencies /app/frontend/node_modules ./node_modules
COPY frontend ./
RUN npm run build

FROM node:24.14.0-bookworm-slim AS runtime

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0
WORKDIR /app/frontend

RUN groupadd --system --gid 10001 sgi \
    && useradd --system --uid 10001 --gid sgi --home-dir /app/frontend sgi

COPY --from=builder --chown=sgi:sgi /app/frontend/.next/standalone ./
COPY --from=builder --chown=sgi:sgi /app/frontend/.next/static ./.next/static

USER sgi
EXPOSE 3000

CMD ["node", "server.js"]
