# Contributing

```bash
make dev      # virtualenv, the package, ruff and pyte
make hooks    # optional: lint on commit, the full check on push
make check    # lint, format check and tests
```

- Open an issue before a large change, so the approach can be agreed first.
- A behaviour change comes with a test that fails without it.
- Tests must not touch the real state folder. Run them through `make test`,
  which points `YVSAI_HOME` at a temporary one.
- Dependencies are pinned exactly. A new one needs a reason in the pull
  request.
- Comments say what the code cannot. Keep them short and in the present tense.

The permission gate (`src/yvsai/tools/permissions.py`) and the sandbox
(`src/yvsai/core/sandbox.py`) are security boundaries. A change there needs a
test for what it must refuse as well as for what it allows.

Contributions are accepted under the Apache License 2.0.
