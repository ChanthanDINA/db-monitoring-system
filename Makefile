.PHONY: bootstrap up down ps logs validate test smoke dashboards reload backup lab
LAB = docker compose -f docker-compose.yml -f docker-compose.lab.yml
CLI = docker compose run --rm -T --no-deps migrate python -m controlplane.cli
bootstrap:
	bash scripts/bootstrap.sh
up:
	docker compose up -d --build
down:
	docker compose down
ps:
	docker compose ps -a
logs:
	docker compose logs -f --tail=200
validate:
	bash scripts/validate.sh
test:
	docker compose -f docker-compose.test.yml run --build --rm tests
smoke:
	python3 scripts/smoke_test.py
dashboards:
	python3 scripts/build_dashboards.py
reload:
	docker compose exec prometheus promtool check config /etc/prometheus/prometheus.yml
	curl -fsS -X POST http://127.0.0.1:9090/-/reload
backup:
	docker compose exec -T backup bash /backup.sh once
lab:
	$(LAB) up -d --build
	$(CLI) import servers < lab/servers.csv
	$(CLI) import instances < lab/instances.csv
