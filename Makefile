# Development entry points. None of this is needed to run yvsai.

VENV ?= .venv
PY := $(VENV)/bin/python
RUFF := $(VENV)/bin/ruff

# This tree's src comes first, so a worktree tests its own code.
export PYTHONPATH := $(abspath src)$(if $(PYTHONPATH),:$(PYTHONPATH))

.PHONY: help test lint fmt fmt-check check hooks dev

help:
	@echo "make dev     install the package plus the dev tools"
	@echo "make test    run the suite; T=tests.test_x runs one module,"
	@echo "             PART=3/12 the third of twelve parts"
	@echo "make lint    ruff check"
	@echo "make fmt     ruff format"
	@echo "make check   lint, format check, then tests"
	@echo "make hooks   install the git hooks from tools/hooks/"

dev:
	test -d $(VENV) || python3 -m venv $(VENV)
	$(PY) -m pip install -e '.[dev]'

# -t . matters: it runs tests/__init__.py, which points YVSAI_HOME at a
# temporary folder before any test touches the state directory.
test:
	$(PY) -X faulthandler -m unittest $(or $(T),$(if $(PART),$(shell \
		$(PY) tools/test_part.py $(PART)),discover -s tests -t .))

lint:
	$(RUFF) check src tests tools

fmt:
	$(RUFF) format src tests tools

fmt-check:
	$(RUFF) format --check src tests tools

check: lint fmt-check test

hooks:
	@for h in pre-commit pre-push; do \
		ln -sf ../../tools/hooks/$$h .git/hooks/$$h; \
	done
