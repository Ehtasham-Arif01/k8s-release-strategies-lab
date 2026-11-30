# k8s-release-strategies-lab — measure rolling, blue-green and canary releases under load.
SHELL := /bin/bash
.DEFAULT_GOAL := help
STRATEGY ?= canary
VERSION  ?= v3-bad
REPEATS  ?= 3

help: ## show this help
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

cluster: ## create minikube + ingress-nginx + Argo Rollouts + Prometheus
	scripts/cluster.sh up

build: ## build v1, v2 and v3-bad and load them into the cluster
	scripts/build.sh

pull: ## pull prebuilt v1, v2 and v3-bad from GHCR instead of building
	scripts/pull.sh

dashboard: ## live dashboard at http://localhost:8090 (open it while a release runs)
	python3 dashboard/server.py

run: ## one measured release: make run STRATEGY=canary VERSION=v3-bad
	scripts/run-experiment.sh $(STRATEGY) $(VERSION) 1

all: ## the full matrix, REPEATS times (default 3), then the report
	REPEATS=$(REPEATS) scripts/run-all.sh

report: ## tables (results/summary.md) and charts (results/charts/)
	python3 analysis/report.py

test: ## unit tests (inside the Docker build) + script and manifest checks
	docker build -q -t release-lab:test app >/dev/null && echo "go vet + go test: ok"
	shellcheck scripts/*.sh
	python3 -m py_compile analysis/*.py dashboard/*.py && echo "python: ok"

clean-results: ## delete raw results, tables and charts
	rm -rf results/raw results/charts results/summary.md results/summary.json

down: ## delete the cluster
	scripts/cluster.sh down

.PHONY: help cluster build pull dashboard run all report test clean-results down
