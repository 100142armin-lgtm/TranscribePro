# Contributing to TranscribePro

Thanks for helping improve TranscribePro. The **Desktop BYO** app is the primary open-source product.

## Reporting bugs

1. Search [Issues](https://github.com/100142armin-lgtm/TranscribePro/issues) first.
2. Include:
   - Windows version
   - App version (About dialog or `package.json`)
   - Edition (**BYO** vs cloud build)
   - Steps to reproduce
   - Expected vs actual
   - Logs from Desktop `logs/` or **Copy diagnostics** (Settings → Advanced)

Security issues: see [SECURITY.md](./SECURITY.md) — do not file public issues for exploitable vulns.

## Development setup (Desktop)

```bash
cd "TranscribePro Desktop"
npm install
pip install -r requirements.txt   # or: npm run prepare:python
npm run dev
npm run electron
```

### Checks before a PR

```bash
cd "TranscribePro Desktop"
npm run typecheck
npm run smoke
# optional full suite:
npm test
```

### Code style

- **Python**: PEP 8; prefer `ruff` if available
- **TypeScript**: `npm run typecheck` must pass
- Match surrounding file style (comments, naming)

## Pull requests

1. Fork + branch: `feat/…`, `fix/…`, `docs/…`, `chore/…`
2. Keep PRs focused on **Desktop BYO**.
3. Do **not** commit:
   - `.env`, API keys, `config/settings.json`
   - `node_modules/`, `.runtime/`, `release/`, recordings, models
4. Describe what you tested (dev Electron and/or packaged build)

### Commit messages

```text
<type>: <short summary>

Optional body.
```

Types: `feat` / `fix` / `refactor` / `docs` / `chore` / `test`

## Project map

```text
TranscribePro Desktop/   # Primary app
```

## Code of conduct

Be respectful and professional in issues, discussions, and reviews.
