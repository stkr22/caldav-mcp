# Contributing

```bash
uv sync --dev                            # needs uv 0.14, see [tool.uv] in pyproject.toml
uv run ruff check . && uv run ruff format --check .
uv run ty check
uv run pytest tests/unit                 # fast, loopback only
uv run pytest tests/integration          # needs a CalDAV server, see below
```

## Integration tests

They run against a real server (Radicale) because most of what matters here - recurrence, ETags, text matching,
MOVE - is behaviour of the protocol, not of our code.

* Dev container: the `radicale` service in `.devcontainer/compose.yml` listens at `http://radicale:5232` on the compose
  network (`CALDAV_TEST_URL` is preset; account in `tests/integration/radicale/users`).
  After a change to `tests/integration/radicale/` or the compose file, rebuild the dev container to apply it.
* Without Docker: `RADICALE_PORT=5233 tests/integration/radicale-local.sh`, then
  `CALDAV_TEST_URL=http://127.0.0.1:5233 uv run pytest tests/integration`.
* Nothing answering skips the suite locally; `CALDAV_REQUIRE_INTEGRATION=1` (CI) makes that a failure.

The clock is fixed at Wednesday 2026-11-25 15:30 Europe/Berlin, so every relative date in a test is explicit.
`test_scale.py` seeds 1,500 events in one request.

## Rules

* Everything an agent can send is validated in `inputs.py`; everything third-party that goes out passes through
  `sanitize.py`. New output fields follow the same rule.
* A tool change needs: a docstring an agent can act on, a test through the real MCP client, and an update to
  `docs/tools.md`. Tool names are part of deployments' allow-lists: renaming is a breaking change.
* Add a tool to `catalogue.py` (the test that compares it with what is registered will tell you if you forget).
* Never print event content, credentials or the API key in logs, errors or the probe.
* Wall-clock vs elapsed time: subtracting two datetimes with the same `tzinfo` ignores DST. Go through UTC when
  you mean elapsed time.
* Lint (`ruff`, line length 120) and types (`ty`) must pass; suppress a rule only on the line, with the reason.

## Releasing

release-please (`.github/workflows/release-please.yml`) opens a release PR from the conventional commits on `main`:
`feat:`, `fix:`, `perf:` and `docs:` lead to a release; `test:`, `ci:`, `refactor:` and `chore:` do not. The PR sets the version in
`pyproject.toml` and `uv.lock` and writes `CHANGELOG.md` from the commit subjects, so do not bump versions by hand.

The release PR runs only the lockfile check and the container build (`scope` in `.github/workflows/ci.yml`), because
the code on `main` already passed the full CI. This relies on the ruleset for `main`: changes only through a PR that is
up to date, with `ci-ok` as the required check.

Merging the release PR creates the tag and the GitHub release, and the release builds the `Containerfile` for
`linux/amd64` and `linux/arm64` and publishes it (`.github/workflows/container-build-push.yml`). Pushing a tag alone
publishes nothing. The repository needs the secrets `APP_ID` and `APP_PRIVATE_KEY`.
