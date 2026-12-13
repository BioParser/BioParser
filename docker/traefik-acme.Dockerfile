# Traefik with a pre-created /letsencrypt directory owned by uid 65534 (nobody).
# Docker copies this ownership and 0700 mode onto a fresh named volume (traefik-acme),
# so Traefik can create and renew /letsencrypt/acme.json (mode 0600) while staying
# non-root, read-only, and capability-free.
FROM traefik:v3.8.0@sha256:00c9734983e74ae35a1fc18eaee9e9da13f3dde95c4e45b3b8c3b60e0dbd2d17

RUN mkdir -p /letsencrypt \
    && chown 65534:65534 /letsencrypt \
    && chmod 0700 /letsencrypt
