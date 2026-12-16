.PHONY: check test install install-dev purge purge-force push

SHELL := /usr/bin/env bash

check:
	python3 scripts/validate/validate-assets.py
	$(MAKE) test

test:
	python3 tests/test_zombie_guard.py
	python3 tests/test_k_window.py
	python3 tests/test_continuous_config.py
	python3 tests/test_edge_resilience.py
	python3 tests/test_ci_tool.py
	python3 tests/test_peer_url.py
	python3 tests/test_metrics.py

install:
	uv tool install --force .

install-dev:
	uv tool install --force --editable .

purge:
	uv tool uninstall fluid || true

purge-force: purge
	rm -rf "$$HOME/.config/fluid" "$$HOME/.local/share/fluid"

push:
	git push gitlab main
	git push github main
