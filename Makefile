.DEFAULT_GOAL := help
SHELL := /bin/zsh

.PHONY: help status check stack-check test push

F := scripts/cli/fluid.sh

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?##' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

status: ## fluid.sh status
	@bash $(F) status

check: ## Validate assets + run all tests under test/
	@bash $(F) status >/dev/null
	@test -x $(F)
	@chmod +x scripts/ops/p2p.py scripts/cli/fluid.sh
	@python3 scripts/validate/validate-assets.py
	@$(MAKE) test

test: ## Run unit tests in test/
	@python3 test/test_zombie_guard.py
	@python3 test/test_k_window.py
	@python3 test/test_continuous_config.py
	@python3 test/test_edge_resilience.py
	@python3 test/test_ci_tool.py
	@python3 test/test_peer_url.py

stack-check: ## fluid.sh status STACK=… (health of one stack)
	@bash $(F) status "$(STACK)"

push: ## Push main → gitlab then github (never origin)
	@branch="$$(git branch --show-current)"; \
	git push gitlab "$$branch" && git push github "$$branch"
