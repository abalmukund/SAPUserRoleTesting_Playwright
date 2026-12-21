# AGENTS.md

Guidance for coding agents (Copilot, Claude Code, Codex, and similar).

The full instructions are in [.github/copilot-instructions.md](.github/copilot-instructions.md);
read that first. The essentials, in case you only read this file:

- **Setup:** `pip install -r requirements.txt`, `python -m playwright install chromium`,
  copy `.env.example` to `.env` and `Input/UserRole_Input.example.csv` to
  `Input/UserRole_Input.csv`.
- **Verify, opening nothing:** `python run.py check`, then `python run.py list`.
- **Run one row first:** `python run.py sequential -k Test1-` (keep the trailing `-`).
- **Offline tests (no SAP system needed):**
  `python -m pytest tests/ --ignore=tests/test_user_role_authorization.py`
- **Before any commit:** `python scripts/scan_for_internal_data.py --staged`

Never request, print or commit a password, `.env`, a real input sheet, a report or
evidence. Ask the user before starting a full run.
