# Production image: API (default), dashboard, or all-in-one demo, selected with MODE.
FROM python:3.11.10-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt ./
# all compiled dependencies ship manylinux wheels, so no compiler is needed in the slim image
RUN pip install -r requirements.txt

COPY src ./src
COPY dashboard ./dashboard
COPY scripts ./scripts
COPY config ./config
COPY sample_data ./sample_data

RUN useradd --create-home --uid 10001 app && mkdir -p /app/data && chown -R app:app /app
USER app

EXPOSE 8000 8501
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=6 \
  CMD python -c "import urllib.request,os,sys; p=os.environ.get('HEALTH_PORT','8000'); u='http://127.0.0.1:%s/%s' % (p, 'ready' if p=='8000' else '_stcore/health'); sys.exit(0 if urllib.request.urlopen(u, timeout=4).status==200 else 1)"

ENTRYPOINT ["sh", "/app/scripts/docker-entrypoint.sh"]
