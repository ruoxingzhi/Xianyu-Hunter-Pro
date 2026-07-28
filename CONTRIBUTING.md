# Contributing

## Before opening an issue

1. Confirm the issue occurs on the latest release or default branch.
2. Search existing issues for the same symptom.
3. Remove cookies, tokens, phone numbers, Profile data, local paths, IP addresses, and private product information from logs.

## Development setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install ruff
```

Run the checks before submitting a pull request:

```powershell
python -m unittest discover -s tests -v
python -m compileall -q src/server tests
ruff check src/server tests --select F
node --check src/browser_extension/content.js
```

Keep changes focused. Do not commit runtime databases, browser Profiles, logs, model files, release artifacts, APKs, signing files, or generated HBuilderX directories.

## Pull requests

- Explain the user-visible problem and the chosen behavior.
- Add regression coverage for runtime, concurrency, storage, or authentication changes.
- Include verification evidence for desktop, browser extension, or App workflows that changed.
- Preserve existing data and API compatibility unless the breaking change is explicitly discussed.
