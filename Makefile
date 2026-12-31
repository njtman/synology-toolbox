.PHONY: test test-previews test-all

# Quick feedback for the one-folder cleanup workflow.
test:
	python3 -B -m unittest discover -s scripts -p test_photo_cleanup.py
	node --test scripts/test_cleanup_dashboard.mjs

test-previews:
	node --test scripts/test_preview_repair.mjs

test-all: test test-previews
