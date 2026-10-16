# LLMFIT dashboard

A local hardware and model-fit dashboard using `llmfit serve`, with optional
Ollama model downloads. The app uses Python's standard library and plain JavaScript.

## Run

Install Python and [llmfit](https://github.com/AlexsJones/llmfit), ensuring `llmfit`
is on PATH. Run `python server.py`, then open <http://127.0.0.1:5000>.
The dashboard reuses an existing llmfit server on port 8787 or starts its own.
Port 5000 is the browser dashboard; port 8787 is the backend API that supplies
hardware and model-fit data. On Windows, `run.bat` starts the dashboard from this
folder and supports restarting it. The server supplies the computer's hostname
when LLMFIT cannot identify the node, including for an already-running backend.

For MCPServer's **server_launcher**, choose **Add → Add folder** and select this
project folder. The launcher reads `run.bat`, creates `.venv_llmfit` on first
start, installs this project in editable mode, and runs `py -m server`. Its port
setting is passed through `LLMFIT_DASHBOARD_PORT` (default 5000); the LLMFIT backend
remains on 8787. Directly running `run.bat` uses the same environment.

Each table heading has a **?** helper: hover for a tooltip, or click/tap it for a
readable explanation and examples. Clicking the heading itself still sorts rows.

For Ollama controls, install [Ollama](https://ollama.com) and start its desktop app
or run `ollama serve`. Ollama must be reachable at `http://127.0.0.1:11434`.
Click **Refresh** after starting it.

- **Available on Ollama** shows catalog models with a mapped Ollama tag.
- **Installed in Ollama** matches exact tags against Ollama's installed models.
  The **Installed** table column still includes installations from other runtimes.
- Expand **Installed Ollama models** to see tags, actual quantizations and disk sizes,
  including installed models that are absent from the displayed LLMFIT catalog.
- **Download** pulls the displayed tag with live progress, one download at a time.
  Progress percentages refer to the current layer. Failures appear beside the progress
  bar; retry using the download button. Keep the page open until the pull finishes.

Ollama's tag can use a different quantization from LLMFIT's **Quant** recommendation;
fit and speed values remain LLMFIT estimates. Models without an `ollama_name` mapping
have no download button. The dashboard works without Ollama, and does not start or
install it automatically. Downloads happen only when a download button is clicked.

## Verify

`python -m unittest -v` runs the HTTP integration tests with fake local services;
no model downloads are performed. Node.js is only needed to run the dashboard logic
tests: `node --test test_dashboard.cjs`.
