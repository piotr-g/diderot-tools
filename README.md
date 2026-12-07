# diderot-tools

Push VS Code Copilot Chat sessions to a self-hosted [Diderot](https://diderot.dev/) server, so
agents can search what earlier chats did, across projects and machines.

`vscode_chat_push.py` reads VS Code's chat session files, converts each chat to an
[ATIF](https://github.com/harbor-framework/harbor/blob/main/rfcs/0001-trajectory-format.md) v1.8
trajectory, and uploads it with Diderot's
[push protocol](https://diderot.dev/docs/session-ingest/#push-protocol)
(`PUT /v1/ingest/agent-sessions/{id}`, `Diderot-Session-Format: atif-json`).

- Python 3.9+, standard library only.
- Finds VS Code, VS Code Insiders and VSCodium on Linux, macOS, Windows, and the Windows side
  from WSL (`/mnt/c/Users/*/AppData/Roaming/...`).
- Handles both session formats: `chatSessions/*.json` and the `*.jsonl` change log.
- Sends a chat again only when it changed, and waits until it has been idle for 5 minutes.

Copilot CLI sessions (`~/.copilot/session-state`) are not handled here. Diderot's own client
ships them: `diderot sessions` (harness `copilot-cli`, Diderot v1.2.0+).

> **Warning:** common secret patterns (API keys, Bearer tokens, private keys) are redacted by
> default before upload (`--no-redact` disables this), but redaction is best-effort, not a
> guarantee. Use `--exclude` or `DIDEROT_EXCLUDE` for sensitive projects. Plain `http://` to
> non-loopback hosts is refused by default to avoid leaking your token on other networks; use
> HTTPS (e.g. Caddy with `DIDEROT_CA_CERT`).

## Files

| File | Purpose |
|---|---|
| `vscode_chat_push.py` | The uploader |
| `vscode-push.env.example` | Settings template (URL and token). Copy it to `~/.config/diderot/vscode-push.env` |
| `diderot-vscode-push.service` | systemd user unit (Linux, WSL) |
| `dev.diderot.vscode-push.plist` | launchd agent template (macOS) |

`vscode-push.env` is in `.gitignore`. Never commit a real token.

## Server requirements

On the Diderot server:

- Session push turned on: `DIDEROT_SESSION_INGEST_SOURCE=push` and a
  `DIDEROT_SESSION_PUSH_REVISION_KEY` of at least 32 bytes (`openssl rand -base64 48`).
- An API token whose identity is in `DIDEROT_SELF_SERVICE_GROUPS`. In the Docker Compose
  quickstart, print it with `docker compose run --rm init cat /keys/api-token`.
- On `/admin/settings/models`: an **Embeddings** model, and a model for **both session-summary
  jobs**. Without them, sessions are stored but not searchable. Pick the embeddings model before
  the first push: changing it later re-indexes everything.

Install the uploader on each machine where you run VS Code, not on the Diderot server. VS Code
keeps chat history on the machine that shows the VS Code window.

## Install on Linux / WSL

Uses a systemd user service. Run as your normal user, not `root`. On WSL, run it inside WSL: the
script finds the Windows VS Code data under `/mnt/c/Users/*/AppData/Roaming/` by itself.

1. Get the files and check Python (3.9 or later):

   ```sh
   git clone git@github.com:piotr-g/diderot-tools.git ~/github/piotr-g/diderot-tools
   cd ~/github/piotr-g/diderot-tools
   python3 --version
   ```

2. Install the script and settings:

   ```sh
   mkdir -p ~/diderot-tools ~/.config/diderot ~/.config/systemd/user
   cp vscode_chat_push.py ~/diderot-tools/
   cp vscode-push.env.example ~/.config/diderot/vscode-push.env
   chmod 600 ~/.config/diderot/vscode-push.env
   nano ~/.config/diderot/vscode-push.env    # set DIDEROT_URL and DIDEROT_TOKEN
   ```

3. Test once without sending anything, then with sending:

   ```sh
   python3 ~/diderot-tools/vscode_chat_push.py --dry-run /tmp/atif-preview
   set -a; . ~/.config/diderot/vscode-push.env; set +a
   python3 ~/diderot-tools/vscode_chat_push.py
   ```

4. Install and start the service:

   ```sh
   cp diderot-vscode-push.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now diderot-vscode-push
   journalctl --user -u diderot-vscode-push -f
   ```

   The log shows `sent <id> <n> steps <title>` for each chat sent.

Notes:

- `systemctl --user` fails with "Failed to connect to user scope bus" when run as `root` over SSH.
  Use your own user account on a machine with a desktop or WSL session.
- WSL starts only when something uses it. To start the service at Windows logon, add a Task
  Scheduler task that runs `wsl.exe -d Ubuntu --exec /bin/true`.
- To keep the service running after you log out of plain Linux: `loginctl enable-linger $USER`.

## Install on macOS

Uses a launchd agent. The script finds `~/Library/Application Support/Code/User` (and Insiders,
VSCodium) by itself.

1. Get the files and check Python (3.9 or later; the Xcode Command Line Tools ship it):

   ```sh
   git clone git@github.com:piotr-g/diderot-tools.git ~/github/piotr-g/diderot-tools
   cd ~/github/piotr-g/diderot-tools
   /usr/bin/python3 --version || xcode-select --install
   ```

2. Install the script and settings:

   ```sh
   mkdir -p ~/diderot-tools ~/.config/diderot ~/Library/LaunchAgents ~/Library/Logs
   cp vscode_chat_push.py ~/diderot-tools/
   cp vscode-push.env.example ~/.config/diderot/vscode-push.env
   chmod 600 ~/.config/diderot/vscode-push.env
   nano ~/.config/diderot/vscode-push.env    # set DIDEROT_URL and DIDEROT_TOKEN
   ```

3. Test once without sending anything, then with sending:

   ```sh
   /usr/bin/python3 ~/diderot-tools/vscode_chat_push.py --dry-run /tmp/atif-preview
   set -a; . ~/.config/diderot/vscode-push.env; set +a
   /usr/bin/python3 ~/diderot-tools/vscode_chat_push.py
   ```

4. Install and start the agent. The plist is a template with two placeholders, because launchd
   does not expand `~` or `$HOME`: `__HOME__` (your home folder) and `__PYTHON__` (the python3 to
   run). `sed` fills both in:

   ```sh
   sed -e "s|__HOME__|$HOME|g" -e "s|__PYTHON__|$(command -v python3)|g" \
     dev.diderot.vscode-push.plist > ~/Library/LaunchAgents/dev.diderot.vscode-push.plist
   grep -c __ ~/Library/LaunchAgents/dev.diderot.vscode-push.plist   # must print 0
   plutil -lint ~/Library/LaunchAgents/dev.diderot.vscode-push.plist
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.diderot.vscode-push.plist
   tail -f ~/Library/Logs/diderot-vscode-push.log
   ```

   It starts now and at every login, and restarts if it crashes.

Notes:

- The agent uses whichever `python3` is first on your `PATH` when you run `sed`. To pin another
  one, replace `$(command -v python3)` with its path, for example `/opt/homebrew/bin/python3`.
- After moving the script or changing Python, run step 4 again, after
  `launchctl bootout gui/$(id -u)/dev.diderot.vscode-push`.
- If macOS asks whether `python3` or `sh` may access files, allow it.

## Managing the service

| Task | Linux / WSL | macOS |
|---|---|---|
| Status | `systemctl --user status diderot-vscode-push` | `launchctl print gui/$(id -u)/dev.diderot.vscode-push \| grep state` |
| Log | `journalctl --user -u diderot-vscode-push -f` | `tail -f ~/Library/Logs/diderot-vscode-push.log` |
| Restart (after editing the env file) | `systemctl --user restart diderot-vscode-push` | `launchctl kickstart -k gui/$(id -u)/dev.diderot.vscode-push` |
| Stop and disable | `systemctl --user disable --now diderot-vscode-push` | `launchctl bootout gui/$(id -u)/dev.diderot.vscode-push` |
| Update the script | copy the new `vscode_chat_push.py` to `~/diderot-tools/`, then restart | same |

## Usage (manual runs)

Load the settings first: `set -a; . ~/.config/diderot/vscode-push.env; set +a`.

```sh
python3 ~/diderot-tools/vscode_chat_push.py --dry-run /tmp/atif-preview   # preview, send nothing
python3 ~/diderot-tools/vscode_chat_push.py --all                          # push once, incl. chats in progress
python3 ~/diderot-tools/vscode_chat_push.py --exclude private-repo         # skip a project
```

| Option | Default | Meaning |
|---|---|---|
| `--server URL` | `$DIDEROT_URL` | Diderot base URL (HTTPS required for non-loopback) |
| `--ca-cert FILE` | `$DIDEROT_CA_CERT` | PEM CA certificate for HTTPS (e.g. Caddy's `root.crt`) |
| `--allow-insecure-http` | `$DIDEROT_ALLOW_INSECURE_HTTP=1` | Allow plain `http://` to non-loopback hosts |
| `--path DIR` | auto-detect | VS Code `User` folder to scan; repeatable |
| `--exclude TEXT` | `$DIDEROT_EXCLUDE` | Skip chats whose file path or workspace contains `TEXT`; repeatable (env: comma-separated) |
| `--no-redact` | `$DIDEROT_REDACT=0` | Disable default best-effort secret redaction before upload |
| `--idle SECONDS` | `300` | Only send files unchanged for this long |
| `--all` | off | Also send chats still being written |
| `--watch SECONDS` | off | Run forever, scanning every `SECONDS` |
| `--dry-run DIR` | off | Write ATIF files to `DIR` instead of pushing |
| `--state FILE` | `~/.local/state/diderot-vscode/state.json` | Record of what was sent |

The token is read only from `DIDEROT_TOKEN`, never from a flag. Without `--watch`, the exit code is
`1` if any push failed.

## HTTPS with a local Caddy CA (no admin rights needed on client)

If your server uses Caddy with `local_certs`, copy Caddy's `root.crt` to
`~/.config/diderot/home-root.crt` and set in `~/.config/diderot/vscode-push.env`:

```sh
DIDEROT_URL=https://diderot.home.arpa
DIDEROT_CA_CERT=/home/you/.config/diderot/home-root.crt
```

This verifies the server's TLS certificate against Caddy's CA directly, without installing a
custom root certificate into the OS trust store.

## How a chat maps to ATIF

- Each request becomes a `user` step.
- Each tool-call round becomes an `agent` step: reply text, reasoning, tool calls with arguments,
  and tool output as `observation`.
- Requests without tool-call rounds fall back to the rendered response text.
- The session ID is VS Code's `sessionId`. The chat title, workspace folder and source file go in
  `extra`.
- Each step carries `extra.stable_step_id`, so Diderot keeps stable record IDs as a chat grows.

## Push behaviour

- A new chat is created with `If-None-Match: *`.
- A changed chat is sent whole again with `If-Match: "<revision>"`.
- If the server holds a revision the state file doesn't know (state lost), the `412` response's
  `ETag` is used and the push is retried.
- `429` and `503` are retried after 5 seconds; other errors are logged as `fail ...` and retried on
  the next pass.
- Bodies are gzip-compressed. The server's default limit is 64 MiB per chat after decompression.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `fail ... HTTP 401` | Wrong or placeholder token in the env file |
| `fail ... HTTP 404` or `405` | Session push is off on the server |
| `fail ... HTTP 403` | Token identity is not in `DIDEROT_SELF_SERVICE_GROUPS` |
| Pushes succeed but nothing is searchable | No embeddings or session-summary model on the Models page |
| `0 files` | No VS Code `User` folder found; pass `--path` |
| Push hangs for about 2 minutes | Server unreachable; the request times out after 120 seconds |

To push everything again, delete `~/.local/state/diderot-vscode/state.json`. The server
recognises unchanged chats, so nothing is duplicated.
