#!/bin/bash
# Starts everything inside the container:
#   1. apply new migrations
#   2. load the demo data, but only into an empty database (a restart keeps orders)
#   3. MockPay and the payment worker in the background, the API in front
# If any of the three processes stops, the container stops too, so the
# platform (Docker, Render, Railway) restarts the whole thing.
set -e

python migrate.py
python seed.py --if-empty

# Stop all three together when the container is asked to stop.
trap 'kill 0' TERM INT

uvicorn mockpay.app:app --host 127.0.0.1 --port 4000 --no-access-log &
python -m app.worker &
uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --no-access-log &

# Wait until the first of them exits, then exit with its status.
wait -n
exit $?
