#!/bin/sh
# MODE=api (default) | dashboard | seed | all
set -e
MODE="${MODE:-api}"
case "$MODE" in
  api)
    exec python -m uvicorn src.main:app --host 0.0.0.0 --port 8000 ;;
  dashboard)
    exec python -m streamlit run dashboard/app.py --server.port 8501 --server.address 0.0.0.0 \
         --server.headless true --browser.gatherUsageStats false ;;
  seed)
    exec python -m scripts.load_sample --api-url "${API_URL:-http://api:8000}" ;;
  all)  # single-container demo: SQLite fallback, API + sample load + dashboard
    python -m uvicorn src.main:app --host 127.0.0.1 --port 8000 &
    python -m scripts.load_sample --api-url http://127.0.0.1:8000
    API_URL=http://127.0.0.1:8000 exec python -m streamlit run dashboard/app.py --server.port 8501 \
         --server.address 0.0.0.0 --server.headless true --browser.gatherUsageStats false ;;
  *) echo "unknown MODE=$MODE" >&2; exit 2 ;;
esac
