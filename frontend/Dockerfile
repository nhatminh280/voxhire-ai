FROM node:22-bookworm-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
# Slow or flaky networks: npm keeps its download cache in a BuildKit cache mount (not in the image) and retries.
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund --fetch-retries=5 --fetch-retry-maxtimeout=120000
COPY . .
ENV NODE_OPTIONS=--max-old-space-size=1024
# A failed model download must fail the build, not ship a build without look-away detection.
ENV VENDOR_STRICT=1
RUN npm run build

FROM nginx:1.30.6-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
