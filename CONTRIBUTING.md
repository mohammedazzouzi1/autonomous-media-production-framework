# Contributing

Thank you for your interest in this project.

## Development setup

Python 3.12 or later.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m unittest discover -s tests -t .
```

## Workflow

1. Open an issue describing the bug or the proposed change before starting larger work.
2. Create a topic branch from the default branch.
3. Keep changes focused; add or update tests for every behaviour change.
4. Run the test suite locally (command above) and make sure it passes.
5. Open a pull request that explains *what* changed and *why*.

## Rules for every contribution

- Never commit credentials, tokens, `.env` files, cookies, databases, logs or generated media.
- Use synthetic data in tests and examples. Do not add real account names, channel identifiers or personal data.
- Add third-party assets or code only when their license allows redistribution, and record them in
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Follow the existing code style; keep functions small and documented.

## Licensing of contributions

This repository does not yet declare an open-source license. Until one is added, please open an issue before
submitting a pull request so the terms of contribution can be agreed.
