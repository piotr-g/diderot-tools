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

Copilot CLI and VS Code Agents window sessions (`~/.copilot/session-state`) are not handled here.
Diderot's own client ships them: `diderot sessions` (harness `copilot-cli`, Diderot v1.2.0+). Run
both if you use both standard VS Code Chat and the Agents window.

> **Warning:** common secret patterns (API keys, Bearer tokens, private keys) are redacted by
> default before upload (`--no-redact` disables this), but redaction is best-effort, not a
> guarantee. Use `--exclude` or `DIDEROT_EXCLUDE` for sensitive projects. Plain `http://` to
> non-loopback hosts is refused by default to avoid leaking your token on other networks; use
> HTTPS (e.g. Caddy with `DIDEROT_CA_CERT`).

## Files

| File | Purpose |
|---|---|
| `vscode_chat_push.py` | The uploader |
| `test_vscode_chat_push.py` | Unit tests (`python3 -m unittest`) |
| `vscode-push.env.example` | Settings template (URL and token). Copy it to `~/.config/diderot/vscode-push.env` |
| `diderot-vscode-push.service` | systemd user unit (Linux, WSL) |
| `dev.diderot.vscode-push.plist` | launchd agent template (macOS) |
| `LICENSE` | MIT license |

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
| `--redact-file FILE` | `$DIDEROT_REDACT_FILE` | File with extra regexes to redact (one per line, `#` comments) |
| `--idle SECONDS` | `300` | Only send files unchanged for this long |
| `--all` | off | Also send chats still being written |
| `--watch SECONDS` | off | Run forever, scanning every `SECONDS` |
| `--dry-run DIR` | off | Write ATIF files to `DIR` instead of pushing |
| `--state FILE` | `~/.local/state/diderot-vscode/state.json` | Record of what was sent |
| `-v`, `--verbose` | off | Print summary line on every `--watch` pass even when nothing changed |

The token is read only from `DIDEROT_TOKEN`, never from a flag. Without `--watch`, the exit code is
`1` if any push failed.

## Secret redaction

Redaction runs on `atif["steps"]` before upload (original VS Code files are never modified).
Built-in patterns scrub:

- PEM private key blocks (`-----BEGIN ... PRIVATE KEY-----`)
- `Authorization: Bearer|Basic|Token ...` and `x-api-key` / `api-key` / `x-auth-token` / `Ocp-Apim-Subscription-Key` headers
- Credentials embedded in URLs (`postgres://`, `mysql://`, `mssql://`, `sqlserver://`, `mongodb://`, `redis://`, `amqp://`, `http(s)://`)
- MS SQL Server connection strings (`Server=...;Password=...;` / `Data Source=...;Pwd=...;`)
- Azure secrets: Storage / Service Bus / Event Hubs / Cosmos / SignalR (`AccountKey=`, `SharedAccessKey=`, `AccessKey=`), App Configuration (`Endpoint=...;Secret=...`), Azure Cache for Redis (`*.redis.cache.windows.net:...,password=...`), SAS signatures (`?sig=` / `&sig=`), and Entra ID client secrets (`*8Q~*`)
- JWTs (`eyJ...`)
- Provider tokens: OpenAI/Anthropic (`sk-...`), GitHub (`ghp_`/`gho_`/`github_pat_`), Slack (`xox*`/`xapp-`), AWS (`AKIA...`), Grafana (`glsa_`/`glc_`), Terraform Cloud (`*.atlasv1.*`), Atlassian (`ATATT3xFfGF0...`), GCP (`AIza...`), Stripe (`sk_live_`/`rk_live_`), npm (`npm_`), PyPI (`pypi-`), Hugging Face (`hf_`)

Add custom patterns (internal domains, custom token prefixes, account IDs) in a text file and
point `--redact-file` or `DIDEROT_REDACT_FILE` at it (one Python regex per line; `#` comments and
blank lines ignored):

```text
# ~/.config/diderot/redact.txt
\bMYORG_[A-Za-z0-9]{20,}\b
\bsecret\.internal\.example\.com\b
```

## TLS / HTTPS setup (Caddy on LAN)

`vscode_chat_push.py` requires HTTPS for any non-loopback host, and Diderot requires HTTPS for
browser sign-in outside `localhost`. On a home LAN (without Tailscale on the client), run
[Caddy](https://caddyserver.com/) with its built-in local CA (`local_certs`) in front of Diderot.

### 1. Server: run Caddy

Replace `<server-lan-ip>` with the server's static LAN IP. `default_bind` binds Caddy only to the
LAN interface so it can coexist with Tailscale Serve on port 443.

```sh
mkdir -p ~/caddy && cd ~/caddy
cat > Caddyfile <<'EOF'
{
	local_certs
	default_bind <server-lan-ip>
}

diderot.home.arpa {
	reverse_proxy 127.0.0.1:9091
}
EOF

cat > compose.yaml <<'EOF'
services:
  caddy:
    image: caddy:2
    restart: unless-stopped
    network_mode: host
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
volumes:
  caddy-data:
EOF

docker compose up -d
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt ./home-root.crt
```

Keep Diderot bound to `127.0.0.1:9091` (quickstart default) and set `DIDEROT_PUBLIC_URL` in
Diderot's compose override:

```yaml
services:
  diderot:
    environment:
      DIDEROT_PUBLIC_URL: https://diderot.home.arpa
      DIDEROT_SESSION_INGEST_SOURCE: push
      DIDEROT_SESSION_PUSH_REVISION_KEY: ${DIDEROT_SESSION_PUSH_REVISION_KEY}
```

Then recreate Diderot (`docker compose up -d --force-recreate`). Keep `caddy-data` and the CA
private key private; do not forward ports 80 or 443 on your router.

### 2. Name resolution

Point `diderot.home.arpa` to `<server-lan-ip>` in your router/Pi-hole local DNS (recommended), or
add it to each client's hosts file:

- Windows: `C:\Windows\System32\drivers\etc\hosts` (WSL inherits it)
- Linux / macOS: `/etc/hosts`

```text
<server-lan-ip> diderot.home.arpa
```

### 3. Client: trust Caddy's root CA

Copy `home-root.crt` from the server:

```sh
mkdir -p ~/.config/diderot
scp <user>@<server-lan-ip>:~/caddy/home-root.crt ~/.config/diderot/home-root.crt
# If the server has no sftp-server (e.g. DietPi/Dropbear):
# ssh <user>@<server-lan-ip> 'cat ~/caddy/home-root.crt' > ~/.config/diderot/home-root.crt
curl --cacert ~/.config/diderot/home-root.crt -s -o /dev/null -w '%{http_code}\n' https://diderot.home.arpa/readyz
```

- **Uploader (no admin rights needed):** set `DIDEROT_URL=https://diderot.home.arpa` and
  `DIDEROT_CA_CERT=/path/to/home-root.crt` in `~/.config/diderot/vscode-push.env`, then restart
  the service.
- **Copilot CLI MCP via `mcp-remote` (no admin rights needed):** pass
  `NODE_EXTRA_CA_CERTS=~/.config/diderot/home-root.crt` in the `mcp-config.json` command and use
  `https://diderot.home.arpa/mcp` (without `--allow-http`).
- **Browser / OS trust (optional, for `/admin` without a warning, and for the `diderot` CLI to
  trust Caddy's local CA):**
  - Firefox / Zen: Settings → Privacy & Security → Certificates → View Certificates → Authorities →
    Import `home-root.crt` (no admin rights needed).
  - Windows (admin): `certutil -addstore -f Root home-root.crt`
  - Linux / WSL (sudo): `sudo cp home-root.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates`
  - macOS (admin): `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain home-root.crt`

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
- `429` and `503` respect the `Retry-After` header (default 5s).
- Network errors and `401`/`403`/`507` abort the current pass immediately; `--watch` backs off
  exponentially up to 30 minutes until the server responds again.
- Permanent per-file rejections (`400`, `409`, `413`, `422`, or >64 MiB) are recorded in state and
  skipped until the file changes.
- State is saved incrementally after each push, and a corrupted `state.json` warns and resets.
- Bodies are gzip-compressed. The server's default limit is 64 MiB per chat after decompression.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `fail ... HTTP 401` | Wrong or placeholder token in the env file |
| `fail ... HTTP 404` or `405` | Session push is off on the server |
| `fail ... HTTP 403` | Token identity is not in `DIDEROT_SELF_SERVICE_GROUPS` |
| Pushes succeed but nothing is searchable | No embeddings or session-summary model on the Models page |
| `0 files` | No VS Code `User` folder found; pass `--path` |
| Pass aborts after ~30 seconds | Server unreachable; `--watch` retries with exponential backoff |

To push everything again, delete `~/.local/state/diderot-vscode/state.json`. The server
recognises unchanged chats, so nothing is duplicated.
