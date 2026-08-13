# Contributing

Contributions should preserve the project's read-only, non-root design.

## Development setup

Fork the repository, create a branch, and run the test suite before making changes:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
python3 -B -m unittest discover -s tests -v
```

The project uses only the Python standard library. Keep compatibility with Python 3.9 and newer.

## Pull requests

- Keep each change focused.
- Add tests for new parsers, paths, or vendor adapters.
- Use direct English names and log messages.
- Do not add root execution, privilege escalation, UI automation, or device-side writes.
- Do not commit case directories, recovered media, serial numbers, logs, or device metadata.
- Describe the Android version, vendor, and storage layout used to validate a new adapter.
- State whether the test data is synthetic or owned by you.

## Vendor adapters

A vendor path alone is not enough to accept a recovery method. Include a reproducible fixture or a precise description of the format. Cache records must be validated structurally before they are exported. Signature matches without format validation should remain observations, not recovered results.

## Style

Use meaningful names, small functions, explicit errors, and standard-library types. Production modules do not use inline comments or module docstrings. User-facing documentation belongs in Markdown files.
