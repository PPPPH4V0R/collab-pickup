# The whole service as one image: the API, the payment worker and MockPay
# (the stand-in payment provider) run in one container; PostgreSQL runs
# separately (a managed database when hosted; see render.yaml).
# Configuration comes from the environment at run time; nothing secret is
# baked into the image.

# A pinned base image, so a rebuild gives the same artifact.
FROM python:3.14-slim

# Run as an ordinary user, not root.
RUN useradd --create-home --uid 10001 collab
WORKDIR /app

# Dependencies first: this layer is cached until requirements.txt changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=collab:collab . .
USER collab

# MockPay runs next to the API in this container; the worker calls it here.
ENV PAYMENT_URL=http://127.0.0.1:4000 \
    PORT=8000 \
    PYTHONUNBUFFERED=1
EXPOSE 8000

# Liveness: the process answers. (Readiness, /readyz, also checks the database.)
# The platform may choose the port, so the check reads PORT too.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT}/healthz')"

CMD ["bash", "deploy/start.sh"]
