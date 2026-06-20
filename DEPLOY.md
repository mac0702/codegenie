# Deploying Code Genie — single-command install

Code Genie is a **terminal tool that runs on the user's own machine**. You don't
host it on a server — you **publish** it so anyone can install and run it with a
single command, exactly like Codebuff (`npm install -g codebuff`).

The Python equivalent is publishing to **PyPI**:

```bash
pip install codegenie-agent
codegenie
```

This guide covers that, plus a faster GitHub-only path for early testers.

> ⚠️ **Do not** deploy the bundled FastAPI web app (`codegenie/main.py`) as the
> "agent". That is the legacy upload-a-ZIP diagnostic app. The terminal agent has
> **no server** — exposing `run_command` / `write_file` over HTTP would give the
> internet shell access to the host. See the security note at the bottom.

---

## Prerequisites

```bash
cd codegenie-app
python -m pip install --upgrade pip build twine
```

You already have a `pyproject.toml` configured with:
- package name `codegenie-agent` (change it if taken — see below)
- console command `codegenie` → `codegenie.cli:main`
- the rule database bundled via `package-data`

---

## Path A — Publish to PyPI (the real single-command install)

### 1. Create a PyPI account + API token
1. Sign up at https://pypi.org/account/register/
2. Verify your email.
3. Go to **Account settings → API tokens → Add API token**.
   - Scope: "Entire account" for the first upload (you can scope it to the
     project afterwards).
   - Copy the token (starts with `pypi-...`). You won't see it again.

### 2. Pick an available name
PyPI names are global. Check availability:
- https://pypi.org/project/codegenie/  → if 404, it's free
- https://pypi.org/project/codegenie-agent/

If your chosen name is taken, edit `name = "..."` in `pyproject.toml`. The
`codegenie` **command** stays the same regardless of the package name (it's set
by `[project.scripts]`).

### 3. (Recommended) Test on TestPyPI first
TestPyPI is a sandbox so you don't burn your real name on a broken build.

```bash
# build the sdist + wheel
python -m build           # creates dist/*.whl and dist/*.tar.gz

# upload to TestPyPI (separate account/token at https://test.pypi.org)
python -m twine upload --repository testpypi dist/*

# try installing it in a clean venv
pip install --index-url https://test.pypi.org/simple/ \
            --extra-index-url https://pypi.org/simple/ codegenie-agent
codegenie --help
```

### 4. Publish to real PyPI
```bash
python -m build
python -m twine upload dist/*
# username:  __token__
# password:  pypi-...your token...
```

### 5. Done — users install with one command
```bash
pip install codegenie-agent
export LLM_PROVIDER=groq
export LLM_API_KEY=your_key   # from https://console.groq.com
codegenie                     # runs in the current directory
```

### Releasing new versions
Bump `version` in `pyproject.toml` (PyPI rejects re-uploading the same version),
then repeat steps 4. Use semantic versions: `0.1.1`, `0.2.0`, etc.

```bash
rm -rf dist/          # clear old artifacts first
python -m build
python -m twine upload dist/*
```

---

## Path B — GitHub install (fastest, no PyPI account needed)

Good for sharing with a few testers before you commit to a PyPI name.

```bash
# push this repo to GitHub, then anyone can:
pip install "git+https://github.com/your-username/codegenie.git#subdirectory=codegenie-app"
codegenie
```

(The `#subdirectory=codegenie-app` part is needed because `pyproject.toml` lives
in the `codegenie-app/` folder, not the repo root. If you make `codegenie-app`
the repo root, drop that suffix.)

---

## Path C — Standalone executable (users without Python)

```bash
pip install pyinstaller
pyinstaller --onefile --name codegenie --collect-data codegenie \
            -c codegenie/cli.py
# produces dist/codegenie (or dist/codegenie.exe on Windows)
```

`--collect-data codegenie` ensures the bundled `data/known_issues.json` is
included. Distribute the single binary; users run `./codegenie`.

---

## Recommended: automate releases with GitHub Actions (Trusted Publishing)

Avoid pasting API tokens into CI. PyPI supports OIDC "Trusted Publishing":

1. On PyPI: **Your project → Publishing → Add a new publisher** and point it at
   your GitHub repo + workflow file.
2. Add `.github/workflows/release.yml`:

```yaml
name: Publish to PyPI
on:
  push:
    tags: ["v*"]
permissions:
  id-token: write          # required for trusted publishing
jobs:
  publish:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: codegenie-app
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - run: pip install build
      - run: python -m build
      - uses: pypa/gh-action-pypi-publish@release/v1
        with:
          packages-dir: codegenie-app/dist
```

Then `git tag v0.1.1 && git push --tags` publishes automatically.

---

## Security note (read before any public exposure)

- The terminal agent runs **real shell commands** and **writes files** on the
  machine it runs on (gated by a `y/N` confirmation). That is correct and safe
  for a user on their own machine.
- **Never** run it against an untrusted project, and **never** wrap it in a web
  service. The FastAPI app in `codegenie/main.py` is the *separate* diagnostic
  tool and must itself be put behind auth (`CODEGENIE_API_KEY`) before any
  public hosting.
- Tell users to keep their `LLM_API_KEY` in an environment variable or a local
  `.env` (which Code Genie loads automatically) — never commit it.
