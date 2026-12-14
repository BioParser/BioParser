# Contributing to BioParser

How we work on the repository, when a change is ready to merge, and how to run the CI checks locally.

For product behaviour and deep technical reference, see [docs/README.md](docs/README.md).

## Branching

- `main` is protected. Do not push to it directly. It should stay production-ready.
- Do all work on feature branches created from an up-to-date `main`.
- Use short, descriptive branch names, for example `feature/fasta-parser`, `fix/empty-file-crash`, or `docs/contributing`.
- Keep branches short-lived. Prefer small pull requests over long-running branches.

## Pull requests

1. Open a pull request from your branch into `main` with a [Conventional Commits](docs/releasing.md#pull-request-titles) title (for example `feat(extract): ...` or `fix(api): ...`).
2. Describe what changed and why. Link the issue when there is one. Use `Closes #n` or `Fixes #n` (for bugs) when this PR finishes the issue. Use `Related to #n` or `#n` in prose to link without auto-closing.
3. **One review is required** before merge. The author cannot approve their own PR.
4. Address review comments or discuss them, then get approval.
5. Merge only when the [definition of done](#definition-of-done) below is satisfied.
6. Prefer **squash merge** so `main` stays a linear, readable history.
7. Delete the feature branch after merge.

Use the [pull request template](.github/pull_request_template.md). For new work, the [task issue template](.github/ISSUE_TEMPLATE/task.md) helps keep scope and acceptance criteria clear.

## Reviews

- Reviewers check correctness, readability, tests, and that `main` will stay usable.
- Approval means you would merge this change.
- Nitpicks are optional. Blocking comments are for bugs, missing tests, or definition-of-done gaps.
- If you are stuck waiting for a review, ping the team.

## Issues and size of work

- One issue should fit in one pull request.
- If a task grows, split it. Half-finished features do not go into `main`.

## Definition of done

A task is done when all of the following are true.

- The agreed acceptance criteria are met. If scope changes, project owners revise or split the task and record the decision.
- Tests cover the new behaviour, including error paths added in the change.
- The change has been tested manually where automated tests are not practical.
- Errors shown to users are clear and actionable.
- The work is on `main` via a pull request with one non-author approval.
- Required GitHub CI checks pass.
- When a staging environment exists, the change is deployed there.

### Coding standards

- Code follows the project's established formatting, naming, and architectural conventions.
- Configuration, credentials, and other secrets are not hard-coded or committed.
- Duplicated logic is avoided where a suitable existing abstraction exists.
- Error handling does not silently ignore failures without a documented reason.
- Logging does not expose sensitive information.

### When applicable

- For dependency changes, new dependencies have a clear purpose and updates do not introduce known compatibility or security issues.
- For HTTP API changes, the OpenAPI schema and generated frontend types stay in sync (see [checks and tests](#checks-and-tests)).
- For changes that affect existing API clients or stored data, backward compatibility and migration needs are considered.
- For changes that add user input, validation and invalid-input behaviour are covered.
- User-facing documentation is updated when using or calling the product has changed.

## Development setup

From the repository root:

- Python **3.13** and [uv](https://docs.astral.sh/uv/) for dependencies.
- Node.js version from [`.nvmrc`](.nvmrc) for the frontend.

Install Python dependencies:

```sh
uv sync
```

Host tools under [`scripts/`](scripts/README.md) run with `uv run python scripts/<name>.py …`, except `generate_secrets.py`, which uses stdlib-only `python3`.

## Local development

### API on the host

```sh
uv run bioparser
```

Serves on `http://127.0.0.1:8080`. Parser and extractor workers in Compose talk to the `mineru` and `vllm` services respectively; a host-only API still needs Redis and Postgres URLs it can reach.

The API reads `.env` when present. `BIOPARSER_REDIS_URL` and `BIOPARSER_DATABASE_URL` are required (empty values are rejected). `.env.example` points Redis at `redis://redis:6379/0`, which only resolves inside Compose, so override both URLs for host runs. Compose uses the `bioparser_app` database role; put its password in `BIOPARSER_DATABASE_URL` or `BIOPARSER_DATABASE_PASSWORD` (and `BIOPARSER_REDIS_PASSWORD` for Redis). Run migrations with `uv run bioparser-migrate` (superuser `bioparser`, then sets `bioparser_app` password).

`BIOPARSER_API_KEY` is required unless you set `BIOPARSER_AUTH_DISABLED=true` for local-only work.

### Web UI

Prerequisites: [Node.js](https://nodejs.org/) matching [`.nvmrc`](.nvmrc) (`fnm use` or `nvm use`).

```sh
cd frontend
npm ci
npm run dev
```

Open `http://localhost:5173/ui/`. The dev server proxies `/api` and `/ready` to `http://127.0.0.1:8080` (`BIOPARSER_DEV_API_ORIGIN` overrides). Run `uv run bioparser` in another terminal, or use `bash bioparser-compose up` so the proxy targets `http://bioparser:8080`.

The UI prompts for the API key on first load (Compose: contents of `secrets/bioparser_api_key`). With `BIOPARSER_AUTH_DISABLED=true`, any key is accepted, so use a real key when testing the key screen.

**Mock mode** runs the UI with no backend:

```sh
cd frontend && npm run dev:mock
```

Open `http://127.0.0.1:5173/ui/`. Fixture jobs cover queued, parsing, failed, and done states; showcase job `22222222-2222-4222-8222-222222222222` exercises table-cell evidence. Browser layout tests use the same mock.

**Grafana link in the UI:** set `VITE_GRAFANA_URL` in `frontend/.env.local` (see `frontend/.env.example`). For the API Docker image, pass `--build-arg VITE_GRAFANA_URL=http://localhost:3000` at build time.

**Serve a production build from the API** without Compose:

```sh
(cd frontend && npm run build)
BIOPARSER_UI_DIST_PATH=frontend/dist uv run bioparser
```

### Host parser and vLLM helpers

Parse a PDF against a running MinerU service (for example the Compose stack):

```sh
uv run python scripts/pdfparse.py tests/parser/fixtures/plos-biology-3000248.pdf -o artifact.json
```

Omit `-o` to print JSON to stdout. PDF viewer and parser details: [docs/parser.md](docs/parser.md).

With Compose up, send a one-off prompt to vLLM (not through the API):

```sh
uv run python scripts/test_prompt.py "Say hello in one sentence"
```

More scripts: [scripts/README.md](scripts/README.md).

## Checks and tests

These mirror [GitHub CI](.github/workflows/ci.yml). Run the ones that match your change before opening a pull request.

### Python (repository root)

```sh
uv run ruff check .
uv run ruff format --check .
./manifests/okd-apply.sh validate
uv run mypy
uv run pytest -m "not integration and not network and not compose"
```

Auto-fix lint and formatting:

```sh
uv run ruff check --fix .
uv run ruff format .
```

### Frontend (`frontend/`)

Same steps as CI's Frontend job:

```sh
cd frontend
npm ci
npm run lint
npm run typecheck
npm run test
npm run build
npm audit --audit-level=high
npm run test:e2e
```

After API schema changes, regenerate types from the repository root:

```sh
cd frontend && npm run gen:api
```

Commit any changes to `frontend/openapi.json` and `frontend/src/api/schema.d.ts`. Auto-fix UI lint:

```sh
cd frontend && npx biome check --write .
```

### Optional markers

```sh
uv run pytest -m network
uv run pytest -m integration   # needs Redis and Postgres; see below
uv run pytest -m compose       # Compose config secrets tests
BIOPARSER_TEST_COMPOSE_STACK=1 uv run pytest tests/test_compose_stack.py   # starts containers
```

Integration tests expect Redis at `BIOPARSER_TEST_REDIS_URL` (default `redis://localhost:6379/15`) and Postgres at `BIOPARSER_TEST_DATABASE_URL` (run `uv run bioparser-migrate` first). Tests whose backing service is unavailable are skipped.

### Pre-commit

Hooks run `uv lock` drift check, ruff, and mypy. Install once:

```sh
uv run pre-commit install
```

Run on all files:

```sh
uv run pre-commit run --all-files
```

Pre-commit does not run frontend checks. Run `npm run lint` in `frontend/` when you touch the UI.

## Repository settings (GitHub)

On `main`, branch protection should require:

- A pull request before merging
- One approving review
- Status checks to pass before merging
- No bypassing the above
