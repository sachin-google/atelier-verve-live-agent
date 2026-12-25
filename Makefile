.PHONY: install dev playground lint format test eval eval-cli seed schemas hygiene tf-fmt tf-validate tf-plan tf-apply

TF_DIR := deployment/terraform
TF_IMAGE := hashicorp/terraform:1.10

install:
	uv sync --python 3.12 --all-extras --dev

dev:
	uv run uvicorn app.fast_api_app:app --host 0.0.0.0 --port $${PORT:-8080} --reload

playground:
	uv run adk web .

lint:
	uv run ruff check app tests evals scripts
	uv run ruff format --check app tests evals scripts
	uv run ty check app
	uv run codespell app tests evals scripts docs README.md deployment

format:
	uv run ruff check --fix app tests evals scripts
	uv run ruff format app tests evals scripts

test:
	uv run pytest -m "not live" -v

eval:
	uv run python evals/run_eval.py

eval-cli:
	uvx google-agents-cli eval run

seed:
	uv run python scripts/seed_catalog.py --force

schemas:
	uv run python scripts/export_schemas.py

hygiene:
	uv run python scripts/check_public_hygiene.py

tf-fmt:
	docker run --rm -u "$$(id -u):$$(id -g)" -v "$$(pwd)/$(TF_DIR):/work" -w /work $(TF_IMAGE) fmt -check -recursive

tf-validate:
	docker run --rm -u "$$(id -u):$$(id -g)" -e HOME=/tmp -v "$$(pwd)/$(TF_DIR):/work" -w /work $(TF_IMAGE) init -backend=false
	docker run --rm -u "$$(id -u):$$(id -g)" -e HOME=/tmp -v "$$(pwd)/$(TF_DIR):/work" -w /work $(TF_IMAGE) validate

tf-plan:
	docker run --rm -u "$$(id -u):$$(id -g)" -e HOME=/tmp \
		-e GOOGLE_OAUTH_ACCESS_TOKEN="$$(gcloud auth print-access-token)" \
		-v "$$(pwd)/$(TF_DIR):/work" -w /work $(TF_IMAGE) plan

tf-apply:
	docker run --rm -u "$$(id -u):$$(id -g)" -e HOME=/tmp \
		-e GOOGLE_OAUTH_ACCESS_TOKEN="$$(gcloud auth print-access-token)" \
		-v "$$(pwd)/$(TF_DIR):/work" -w /work $(TF_IMAGE) apply
