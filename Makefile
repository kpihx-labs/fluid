.PHONY: check test install install-dev purge purge-force push

SHELL := /usr/bin/env bash
export PYTHONPATH := src

check:
	python3 -m fluid.validate.assets
	$(MAKE) test

test:
	python3 tests/test_setup_cleanup.py
	python3 tests/test_zombie_guard.py
	python3 tests/test_k_window.py
	python3 tests/test_continuous_config.py
	python3 tests/test_edge_resilience.py
	python3 tests/test_ci_tool.py
	python3 tests/test_peer_url.py
	python3 tests/test_metrics.py
	python3 tests/test_notify.py
	python3 tests/test_snapshot_http.py
	python3 tests/test_parity.py
	python3 tests/test_api_contract.py
	python3 tests/test_external_stacks_sync.py
	python3 tests/test_current_infra.py
	python3 tests/test_validate_assets.py
	python3 tests/test_adguard_config.py
	python3 tests/test_routing_invariants.py
	python3 tests/test_place_prereq.py
	python3 tests/test_backup_retention.py
	python3 tests/test_continuous_health.py
	python3 tests/test_continuous_ignore.py
	python3 tests/test_syncthing_identity.py
	python3 tests/test_timer_selfheal.py
	python3 tests/test_snapshot_sqlite_volume.py
	python3 tests/test_snapshot_partial.py
	python3 tests/test_snapshot_volume_tar.py
	python3 tests/test_sqlite_helper.py
	python3 tests/test_global_keep_cap.py
	python3 tests/test_resilience_v2.py

install:
	uv tool install --force --reinstall .

install-dev:
	uv tool install --force --reinstall --editable .

purge:
	uv tool uninstall fluid || true

purge-force: purge
	rm -rf "$$HOME/.config/fluid" "$$HOME/.local/share/fluid"

push:
	git push gitlab main
	git push github main
