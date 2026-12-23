#!/usr/bin/env bash
set -euo pipefail

export REVIEW_STORE_URL="http://127.0.0.1:8001"
export VECTOR_SEARCH_URL="http://127.0.0.1:8002"
export ANALYTICS_URL="http://127.0.0.1:8003"
export QA_AGENT_URL="http://127.0.0.1:8004"

# Ensure SQLite DB exists at runtime
if [ ! -f /app/shared/reviews.db ]; then
  python /app/shared/database.py
fi

# Start all 5 FastAPI microservices on loopback
PIDS=()
cleanup() {
  for pid in "${PIDS[@]}"; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup SIGTERM SIGINT EXIT

gunicorn -k uvicorn.workers.UvicornWorker -w 1 -b 127.0.0.1:8001 --chdir /app/services/review_store main:app &
PIDS+=($!)

gunicorn -k uvicorn.workers.UvicornWorker -w 1 -b 127.0.0.1:8002 --timeout 180 --chdir /app/services/vector_search main:app &
PIDS+=($!)

gunicorn -k uvicorn.workers.UvicornWorker -w 1 -b 127.0.0.1:8003 --chdir /app/services/analytics main:app &
PIDS+=($!)

gunicorn -k uvicorn.workers.UvicornWorker -w 1 -b 127.0.0.1:8004 --timeout 120 --chdir /app/services/qa_agent main:app &
PIDS+=($!)

gunicorn -k uvicorn.workers.UvicornWorker -w 1 -b 127.0.0.1:8000 --timeout 120 --chdir /app/services/gateway main:app &
PIDS+=($!)

# Wait briefly for gateway before exposing Nginx on 7860
echo "[VoxAuditor] Starting microservices..."
for i in $(seq 1 60); do
  if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" 2>/dev/null; then
    echo "[VoxAuditor] Gateway is up."
    break
  fi
  sleep 2
done

mkdir -p /tmp/nginx_client_body /tmp/nginx_proxy /tmp/nginx_fastcgi /tmp/nginx_uwsgi /tmp/nginx_scgi
echo "[VoxAuditor] Starting Nginx on port 7860..."
nginx -c /etc/nginx/hf-nginx.conf -g "daemon off;" &
NGINX_PID=$!
PIDS+=($NGINX_PID)

wait "$NGINX_PID"
