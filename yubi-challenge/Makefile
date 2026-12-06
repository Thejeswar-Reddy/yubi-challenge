.PHONY: run run-lite down logs test test-fast bench loadtest sample lock

IMAGE := yubi-voice-safety:1.0

## ONE COMMAND: build image, start Postgres + API + dashboard, init DB, load sample data, run the pipeline.
run:
	docker compose up --build -d --wait db api dashboard
	docker compose run --rm seed
	@echo ""
	@echo "API docs : http://localhost:8000/docs"
	@echo "Dashboard: http://localhost:8501"

## Single container (SQLite fallback, no Compose): API + sample load + dashboard.
run-lite:
	docker build -t $(IMAGE) .
	docker run --rm -e MODE=all -p 8000:8000 -p 8501:8501 $(IMAGE)

down:
	docker compose --profile tools down -v

logs:
	docker compose logs -f api

test:
	python -m pytest tests -q

test-fast:
	python -m pytest tests/unit tests/invariants -q

bench:
	python -m scripts.run_benchmarks

loadtest:
	python -m scripts.run_load_test --api-url http://localhost:8000

sample:
	python -m scripts.generate_sample_data

## Freeze the fully resolved dependency set from the built image (commit the result).
lock:
	docker run --rm --entrypoint pip $(IMAGE) freeze > requirements.lock
