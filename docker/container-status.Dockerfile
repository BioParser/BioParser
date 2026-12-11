# check=error=true
#
# container-status: logs the state and the health check result of each container
# in this Compose project, for the uptime panels in Grafana. One Python file with
# the standard library only, on the same Python base as the app images.

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

COPY container-status/container_status.py /app/container_status.py

# nobody. The only file it writes is the heartbeat in /tmp (a tmpfs in Compose).
USER 65534:65534

# Fails when Docker has not answered for 60 s or more.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=5s --retries=3 \
    CMD ["python", "-I", "/app/container_status.py", "--check-heartbeat"]

# -I: no user site, no PYTHON* variables, no script directory on sys.path. The
# script flushes each line itself, so the output is not held in a buffer.
ENTRYPOINT ["python", "-I", "/app/container_status.py"]
