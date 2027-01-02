# Contributing

Thanks for helping. Please also read the [code of conduct](CODE_OF_CONDUCT.md).

## Setup

Follow [docs/development.md](docs/development.md).

## Pull requests

- Keep a change focused, and add offline tests for new behaviour.
- Unit tests must not use the network or real keys.
- `python -m unittest` (from `tests/`) and `ruff check .` must pass.
- Type-annotate new code.
- Update the docs and the `Unreleased` section of [CHANGELOG.md](CHANGELOG.md).
- Do not credit Claude Code or another AI tool as a commit co-author.
- Do not commit API keys, request logs, saved third-party responses or personal
  data.
- Back any accuracy or performance claim with a committed script that
  reproduces it.
- A new source must be optional, fail without breaking a search, and have its
  data flow listed in [docs/privacy.md](docs/privacy.md).

Contributions are accepted under the [MIT licence](LICENSE).

## Reporting bugs

Use the issue templates. Remove keys and private queries from logs first. For
security problems see [SECURITY.md](SECURITY.md).
