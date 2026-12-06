.DEFAULT_GOAL := help
SHELL := /bin/zsh

.PHONY: help status check stack-check push

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?##' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-16s %s\n", $$1, $$2}'

status: ## fluid.sh status
	@bash scripts/fluid.sh status

check: ## Validate stacks.jsonc parses + scripts executable
	@bash scripts/fluid.sh status >/dev/null
	@test -x scripts/fluid.sh
	@python3 -c 'import pathlib,re,json; p=pathlib.Path("assets/stacks.jsonc"); t=re.sub(r"(?m)^[ \t]*//.*\n","",p.read_text()); json.loads(t); print("stacks.jsonc OK")'

stack-check: ## fluid.sh check STACK=…
	@bash scripts/fluid.sh check "$(STACK)"

push: ## Push main → gitlab then github (never origin)
	@branch="$$(git branch --show-current)"; \
	git push gitlab "$$branch" && git push github "$$branch"
