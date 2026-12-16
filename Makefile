.PHONY: lint typecheck test contract-test demo

lint:
	ruff check routellm tests

typecheck:
	mypy routellm/contracts routellm/stubs

test:
	pytest -q

contract-test:
	pytest tests/contract -q

demo:
	docker compose -f deploy/docker-compose.yml up --build
