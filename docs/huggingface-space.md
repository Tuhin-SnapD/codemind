# Run the CodeMind Space launcher

The [Hugging Face Space](https://huggingface.co/spaces/Tuhin-SnapD/codemind)
serves the CodeMind API and workbench from this repository. A push to `main`
triggers [the sync workflow](../.github/workflows/sync-to-hf.yml), which uploads
the checkout with `hf upload`. The workflow authenticates with a Hugging Face
trusted publisher through OIDC. It does not store a Hugging Face token. The
Space rebuilds from that upload and starts [`space/app.py`](../space/app.py), the
entry point declared in the README metadata.

## What happens at startup

1. The launcher reports startup to ZeroGPU if that runtime is available and
   creates the data directory.
2. If the writable checkout lacks `src/codemind/main.py`, the launcher copies
   the source checkout there, excluding `.git`, `space`, `__pycache__`, and
   `*.pyc`. It creates a Git snapshot so CodeMind can index that checkout at a
   real commit. An already committed staged checkout is reused.
3. It runs `python -m alembic upgrade head` from the staged checkout against
   SQLite at `<data-dir>/codemind.db`. Uvicorn then serves `codemind.main:app`
   on `0.0.0.0` and the selected port.
4. It polls `/api/v1/health/ready` for up to three minutes, then attempts to
   register and index the staged checkout followed by each public demo repo.
   Seed ingestion is sequential. Failure of one repo does not stop the rest,
   and the API can be used while indexing continues.

The Space declares the Gradio SDK, but the launcher starts Uvicorn directly
instead of calling Gradio's `Blocks.launch()`. The optional `@spaces.GPU`
function lets ZeroGPU detect a decorated function at startup. CodeMind never
calls that function. The launcher sends the report that Gradio would normally
send itself; a plain CPU install without the `spaces` package skips this step.

## Launcher settings

| Variable | Default | Effect |
| --- | --- | --- |
| `CODEMIND_REPO` | `/tmp/codemind-repo` | Writable checkout to stage and index. Use a separate directory from the source checkout. |
| `CODEMIND_DATA_DIR` | `/tmp/codemind-data` | Directory containing `codemind.db`. Use a persistent directory if you need to keep local data between runs. |
| `PORT` | `GRADIO_SERVER_PORT`, then `7860` | Port on which Uvicorn listens. A nonempty `PORT` takes priority. |
| `GRADIO_SERVER_PORT` | Unset | Serves as the port fallback when `PORT` is unset or empty. |

The launcher sets `PYTHONPATH` to the staged `src` directory and
`CODEMIND_DATABASE_URL` to the SQLite file above. It forces
`CODEMIND_AUTH_MODE=local_dev`, enables `CODEMIND_WORKER_INLINE_FALLBACK`, and
allows the staged checkout and its parent as local source roots. The Space's
`/tmp` checkout and database are disposable across Space restarts.

## Run it from a local checkout

Use Python 3.12 or newer and Git. From the repository root, create the virtual
environment outside the checkout so the launcher does not copy it when staging:

```bash
python3.12 -m venv /tmp/codemind-space-venv
/tmp/codemind-space-venv/bin/python -m pip install .
CODEMIND_REPO="$(mktemp -d)" CODEMIND_DATA_DIR="$(mktemp -d)" \
  PORT=7860 /tmp/codemind-space-venv/bin/python space/app.py
```

Open <http://127.0.0.1:7860/>. The launcher's local development auth and plain
HTTP are for a trusted environment. The launcher does not provision OpenSearch,
Qdrant, or Neo4j. Public demo seeding requires network access to GitHub. The
fresh directories in the example make each run independent; set explicit paths
to reuse a staged checkout and database.

The public demos are Flask (Python), Express (JavaScript), Gin (Go), and
`spring-petclinic` (Java). Together they give the parser and workbench examples in several
languages without requiring credentials. To shorten a local run, edit
`DEMO_REPOSITORIES` in your local `space/app.py` before starting. Set it to `()`
to skip the public demos. The local staged CodeMind checkout is still indexed.
There is no environment variable to disable seeding entirely.
