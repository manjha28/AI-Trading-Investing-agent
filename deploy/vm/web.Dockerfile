# Builds the Vite app and serves it with Caddy, which also gets the certificate and proxies /api (incl. WebSockets) to the API.
FROM node:22-alpine AS build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM caddy:2
COPY deploy/vm/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/frontend/dist /srv
