.DEFAULT_GOAL := help
SHELL := /bin/zsh

.PHONY: help status check stack-check push

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?##' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

status: ## fluid.sh status
	@bash scripts/fluid.sh status

check: ## Validate jsonc/json + scripts executable
	@bash scripts/fluid.sh status >/dev/null
	@test -x scripts/fluid.sh
	@chmod +x scripts/p2p.py
	@python3 scripts/validate-assets.py

stack-check: ## fluid.sh check STACK=…
	@bash scripts/fluid.sh check "$(STACK)"

push: ## Push main → gitlab then github (never origin)
	@branch="$$(git branch --show-current)"; \
	git push gitlab "$$branch" && git push github "$$branch"
