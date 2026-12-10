# Copilot instructions

Single-script tool: `vscode_chat_push.py` uploads VS Code Copilot Chat sessions to a self-hosted Diderot server as ATIF v1.8 trajectories. Python 3.9+, **standard library only** (no dependencies, no build, no linter).

## Commands

```sh
python3 -m unittest                                   # all tests
python3 -m unittest test_vscode_chat_push.TestClass.test_name   # single test
python3 vscode_chat_push.py --dry-run /tmp/atif -v    # convert only, write ATIF files, no network
python3 vscode_chat_push.py --watch 300               # daemon mode (needs DIDEROT_URL / DIDEROT_TOKEN)
```

## Architecture

Pipeline in `vscode_chat_push.py`:

1. `default_roots` / `session_files` find chat files for VS Code, Insiders, VSCodium on Linux/macOS/Windows and WSL (`/mnt/c/Users/*/AppData/Roaming`).
2. `load_session` reads both formats: `chatSessions/*.json` and the `*.jsonl` change log.
3. `to_atif` converts a session to an ATIF trajectory; session IDs are deterministic (`session_uuid`, `ID_NAMESPACE`).
4. `redact_value` scrubs secrets from `steps` (unless `--no-redact`).
5. `push` does `PUT /v1/ingest/agent-sessions/{id}` with `If-None-Match: *` for new sessions and `If-Match: "<revision>"` for known ones. It adopts the server's ETag on 412 and retries on 429/503.
6. `run_once` loops over files and tracks per-file state (mtime, size, sha256, revision) in `$XDG_STATE_HOME/diderot-vscode/state.json`, so a chat is re-sent only when its content changed. Chats are skipped until idle (`--idle`, default 300s) unless `--all`.

Error handling contract in `run_once`: unreadable/permanent rejects (`PERMANENT_REJECT_CODES`: 400/409/413/422) are recorded in state and skipped; auth/quota errors (`ABORT_PASS_CODES`: 401/403/507) and `OSError` abort the whole pass; one bad file must never stop the others. Save state after each successful push.

Deployment files (`diderot-vscode-push.service` systemd, `dev.diderot.vscode-push.plist` launchd, `vscode-push.env.example`) run the script with `--watch`; the script is copied to `~/diderot-tools/` on install, so keep it a single self-contained file.

## Conventions

- Never commit a real token; `vscode-push.env` is gitignored.
- Plain `http://` to non-loopback hosts is refused unless `--allow-insecure-http`; keep that guard (`validate_server_url`).
- Redaction is best-effort: add new patterns to `SECRET_PATTERNS` and cover them in tests.
- Copilot CLI / Agents-window sessions (`~/.copilot/session-state`) are out of scope; Diderot's own `diderot sessions` handles them.
- Update README.md when changing flags, env vars, or install steps.
