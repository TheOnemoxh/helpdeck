# syntax=docker/dockerfile:1.7
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ARG VITE_API_URL=http://localhost:8000
ENV VITE_API_URL=$VITE_API_URL
RUN npm run build

# Unprivileged nginx: runs as uid 101 and listens on 8080.
FROM nginxinc/nginx-unprivileged:1.31-alpine
ARG VITE_API_URL=http://localhost:8000
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY security-headers.conf /tmp/security-headers.conf
USER root
# The CSP must allow the API origin the bundle was built for.
RUN sed "s|\${API_ORIGIN}|${VITE_API_URL}|" /tmp/security-headers.conf > /etc/nginx/security-headers.conf \
    && rm /tmp/security-headers.conf \
    && nginx -t
USER 101
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
