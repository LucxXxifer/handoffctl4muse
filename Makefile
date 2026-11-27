PYTHON ?= python3
OUT ?= $(CURDIR)/dist

.PHONY: test release

test:
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(CURDIR)/src" "$(PYTHON)" -B -m unittest discover -s tests -p 'test_*.py'

release: test
	"$(PYTHON)" -B tools/make_release.py --out "$(OUT)"
