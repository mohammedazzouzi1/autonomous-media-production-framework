# Security Policy

## Supported versions

Only the latest commit on the default branch receives security fixes.

## Reporting a vulnerability

Please report suspected vulnerabilities privately through GitHub's
**Security → Report a vulnerability** form (private vulnerability reporting) on this repository.
Do not open a public issue for a security problem and do not include secrets, tokens or personal data in a report.

You can expect an acknowledgement within a few days. Confirmed issues are fixed on the default branch and noted in
[CHANGELOG.md](CHANGELOG.md).

## Security model of this repository

- The repository contains **no credentials**. Configuration files ending in `.example.*` contain placeholders only.
- Real secrets belong in environment variables or in an ignored local file; they are never read by the test suite
  or by the demonstration mode.
- Demonstrations and tests use synthetic data and mocked providers. They never contact a publishing platform,
  never use paid APIs and never require network access unless a section of the README says otherwise.
- `.gitignore` is a convenience, not a security boundary: review `git status` before every commit.

