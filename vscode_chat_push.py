#!/usr/bin/env python3
"""Push VS Code Copilot Chat sessions to a Diderot server as ATIF.

Reads VS Code's chat session files (workspaceStorage/*/chatSessions/*.json and
*.jsonl, plus globalStorage/emptyWindowChatSessions), converts each session to
an ATIF v1.8 trajectory, and PUTs it to
/v1/ingest/agent-sessions/{session_id} with Diderot-Session-Format: atif-json,
following Diderot's push protocol (If-None-Match: * to create, If-Match to
replace).

Copilot CLI sessions (~/.copilot/session-state), including VS Code's
"agent host" chats stored there, are not handled here: Diderot's own
`diderot sessions` client ships them (harness copilot-cli, v1.2.0+).

Common secret patterns (API keys, Bearer tokens, private keys) are redacted by
default before upload (`--no-redact` disables this). Redaction is best-effort,
not a guarantee; use `--exclude` / `DIDEROT_EXCLUDE` for sensitive projects.

Standard library only. Python 3.9+.
"""

import argparse
import glob
import gzip
import hashlib
import ipaddress
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
ID_NAMESPACE = uuid.UUID("5d3c1f0e-6b1a-4f5e-9a51-2a7c7c0d1e11")
EMPTY = (None, "", [], {})
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024
PERMANENT_REJECT_CODES = frozenset({400, 409, 413, 422})
ABORT_PASS_CODES = frozenset({401, 403, 507})
MAX_WATCH_BACKOFF = 1800

SECRET_PATTERNS = (
    # PEM private keys
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
     "[REDACTED_PRIVATE_KEY]"),
    # HTTP Authorization / API key headers
    (re.compile(r"(Authorization\s*:\s*(?:Bearer|Basic|Token)\s+)[A-Za-z0-9._~+/=-]{20,}", re.IGNORECASE),
     r"\1[REDACTED]"),
    (re.compile(r"((?:x-api-key|api-key|x-auth-token|ocp-apim-subscription-key)\s*:\s*)[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE),
     r"\1[REDACTED]"),
    # URLs with embedded credentials (postgres, mssql, redis, http, etc.)
    (re.compile(r"((?:postgres(?:ql)?|mysql|mssql|sqlserver|mongodb(?:\+srv)?|rediss?|amqps?|https?)://[^/\s:@]+:)[^@\s/]+(@)", re.IGNORECASE),
     r"\1[REDACTED]\2"),
    # MS SQL Server connection strings (ADO.NET / ODBC)
    (re.compile(r"((?:Server|Data Source)\s*=[^\r\n;]+;[^\r\n]*?\b(?:Password|Pwd)\s*=\s*)[^;\r\n\"']+", re.IGNORECASE),
     r"\1[REDACTED]"),
    (re.compile(r"(\b(?:Password|Pwd)\s*=\s*)[^;\r\n\"']+(?=;[^\r\n]*\b(?:Server|Data Source|Initial Catalog|Database)\s*=)", re.IGNORECASE),
     r"\1[REDACTED]"),
    # Azure secrets (Storage, Service Bus, Event Hubs, Cosmos, App Config, Redis, SAS, Entra ID)
    (re.compile(r"((?:AccountKey|SharedAccessKey|AccessKey)\s*=\s*)[^;\s\"']{16,}", re.IGNORECASE),
     r"\1[REDACTED]"),
    (re.compile(r"(Endpoint\s*=\s*https?://[^\s;]+;[^\r\n]*?\bSecret\s*=\s*)[^;\s\"']{16,}", re.IGNORECASE),
     r"\1[REDACTED]"),
    (re.compile(r"(\.redis\.cache\.windows\.net:\d+,\s*password=)[^,\s\"']+", re.IGNORECASE),
     r"\1[REDACTED]"),
    (re.compile(r"([?&]sig=)[A-Za-z0-9%+/=]{20,}"),
     r"\1[REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9_~.-]{3}8Q~[A-Za-z0-9_~.-]{31,}\b"), "[REDACTED]"),
    # JWTs
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
    # Provider tokens
    (re.compile(r"\bsk-(?:ant-|proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bxapp-[A-Za-z0-9-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (re.compile(r"\bglsa_[A-Za-z0-9]{32}_[A-Fa-f0-9]{8}\b"), "[REDACTED]"),
    (re.compile(r"\bglc_[A-Za-z0-9+/=]{32,}\b"), "[REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9]{14}\.atlasv1\.[A-Za-z0-9_-]{60,}\b"), "[REDACTED]"),
    (re.compile(r"\bATATT3xFfGF0[A-Za-z0-9_-]{40,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), "[REDACTED]"),
    (re.compile(r"\bpypi-[A-Za-z0-9_-]{40,}\b"), "[REDACTED]"),
    (re.compile(r"\bhf_[A-Za-z0-9]{30,}\b"), "[REDACTED]"),
)


# ---------------------------------------------------------------- discovery

WSL_SKIP_USERS = frozenset({"Public", "Default", "Default User", "All Users"})


def default_roots():
    """VS Code user-data dirs that may hold chat sessions on this machine."""
    home = os.path.expanduser("~")
    flavours = ["Code", "Code - Insiders", "VSCodium"]
    roots = []
    for f in flavours:
        roots.append(os.path.join(home, ".config", f, "User"))
        roots.append(os.path.join(home, "Library", "Application Support", f, "User"))
        if os.environ.get("APPDATA"):
            roots.append(os.path.join(os.environ["APPDATA"], f, "User"))
        # WSL: the Windows side's VS Code, where the chat UI keeps its sessions.
        for candidate in glob.glob(os.path.join("/mnt/c/Users/*/AppData/Roaming", f, "User")):
            win_user = candidate.split("/")[4]
            if win_user not in WSL_SKIP_USERS:
                roots.append(candidate)
    return [r for r in dict.fromkeys(roots) if os.path.isdir(r)]


def session_files(roots):
    files = []
    for root in roots:
        for pattern in ("workspaceStorage/*/chatSessions/*.json",
                        "workspaceStorage/*/chatSessions/*.jsonl",
                        "globalStorage/emptyWindowChatSessions/*.json",
                        "globalStorage/emptyWindowChatSessions/*.jsonl"):
            files.extend(glob.glob(os.path.join(root, pattern)))
    return sorted(files)


def workspace_folder(path):
    """The folder/workspace URI of the window a session belongs to, if known."""
    ws = os.path.join(os.path.dirname(os.path.dirname(path)), "workspace.json")
    try:
        with open(ws, encoding="utf-8") as fh:
            data = json.load(fh)
        return data.get("folder") or data.get("workspace")
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- loading

def load_session(path):
    """Return the session object, replaying the .jsonl mutation log if needed.

    The .jsonl form is an append-only log: kind 0 is a full snapshot, kind 1
    sets the value at key path k (no v deletes it), kind 2 appends v to the
    array at k, after truncating it to index i when i is given.
    """
    with open(path, encoding="utf-8") as fh:
        if path.endswith(".json"):
            return json.load(fh)
        doc = None
        for line in fh:
            if not line.endswith("\n"):
                break  # ignore incomplete trailing line from an in-progress write
            if not line.strip():
                continue
            op = json.loads(line)
            kind, keys = op.get("kind"), op.get("k") or []
            if kind == 0:
                doc = op.get("v")
                continue
            if doc is None:
                continue  # an unsent draft: no snapshot yet
            parent = doc
            for key in keys[:-1]:
                parent = parent[key]
            if kind == 1:
                if not keys:
                    continue
                if "v" in op:
                    parent[keys[-1]] = op["v"]
                elif isinstance(parent, dict):
                    parent.pop(keys[-1], None)
            elif kind == 2:
                arr = parent[keys[-1]] if keys else doc
                if "i" in op:
                    del arr[op["i"]:]
                arr.extend(op.get("v") or [])
        return doc


# ---------------------------------------------------------------- conversion

def iso(ms):
    if not isinstance(ms, (int, float)) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def collect_text(node, out):
    """Flatten a tool result: plain strings, or a prompt-tsx node tree."""
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, list):
        for item in node:
            collect_text(item, out)
    elif isinstance(node, dict):
        if isinstance(node.get("text"), str):
            out.append(node["text"])
        for key in ("value", "node", "children"):
            if key in node:
                collect_text(node[key], out)


def tool_result_text(result):
    out = []
    for item in (result or {}).get("content") or []:
        collect_text(item.get("value") if isinstance(item, dict) else item, out)
    return "".join(out)


def text_of(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(v for v in value if isinstance(v, str))
    return ""


def parse_args(raw):
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
    except ValueError:
        parsed = None
    return parsed if isinstance(parsed, dict) else {"input": raw}


def response_fallback(parts):
    """Agent text and reasoning from the rendered response, for requests
    without toolCallRounds (cancelled, or older non-agent requests)."""
    text, reasoning = [], []
    for part in parts or []:
        kind = part.get("kind")
        if kind is None:
            value = part.get("value")
            text.append(value if isinstance(value, str) else "")
        elif kind == "markdownContent":
            text.append(text_of((part.get("content") or {}).get("value")))
        elif kind == "thinking":
            reasoning.append(text_of(part.get("value")))
        elif kind == "toolInvocationSerialized":
            msg = part.get("pastTenseMessage") or part.get("invocationMessage") or {}
            msg = msg.get("value") if isinstance(msg, dict) else msg
            if isinstance(msg, str) and msg:
                text.append(f"\n[tool] {msg}\n")
    return "".join(text).strip(), "".join(reasoning).strip()


def session_uuid(raw_id, path):
    raw_id = (raw_id or "").lower()
    if UUID_RE.match(raw_id):
        return raw_id
    return str(uuid.uuid5(ID_NAMESPACE, raw_id or path))


def unique(value, used):
    while value in used:
        value += "'"
    used.add(value)
    return value


def to_atif(session, path, ws=None):
    steps, used_ids, used_calls = [], set(), set()
    agent_version, model = "unknown", None

    def add(step, stable_id):
        step = {k: v for k, v in step.items() if v not in EMPTY}
        step.setdefault("message", "")
        step["step_id"] = len(steps) + 1
        step["extra"] = {"stable_step_id": unique(stable_id, used_ids)}
        steps.append(step)

    for n, req in enumerate(session.get("requests") or []):
        req_id = req.get("requestId") or f"request-{n}"
        agent_version = (req.get("agent") or {}).get("extensionVersion") or agent_version
        step_model = (req.get("modelId") or "").removeprefix("copilot/") or None
        model = step_model or model
        add({"source": "user", "message": (req.get("message") or {}).get("text"),
             "timestamp": iso(req.get("timestamp"))}, req_id)

        meta = (req.get("result") or {}).get("metadata") or {}
        rounds = meta.get("toolCallRounds") or []
        results = meta.get("toolCallResults") or {}
        if not rounds:
            text, reasoning = response_fallback(req.get("response"))
            if text or reasoning:
                add({"source": "agent", "message": text, "reasoning_content": reasoning,
                     "model_name": step_model}, f"{req_id}:response")
            continue
        for r, rnd in enumerate(rounds):
            calls, obs = [], []
            for call in rnd.get("toolCalls") or []:
                call_id = unique(call.get("id") or f"{req_id}:{r}:{len(calls)}", used_calls)
                calls.append({"tool_call_id": call_id,
                              "function_name": call.get("name") or "unknown",
                              "arguments": parse_args(call.get("arguments"))})
                if call.get("id") in results:
                    obs.append({"source_call_id": call_id,
                                "content": tool_result_text(results[call["id"]])})
            add({"source": "agent", "message": text_of(rnd.get("response")),
                 "reasoning_content": text_of((rnd.get("thinking") or {}).get("text")),
                 "model_name": step_model, "tool_calls": calls,
                 "observation": {"results": obs} if obs else None,
                 "timestamp": iso(rnd.get("timestamp"))},
                f"{req_id}:round:{rnd.get('id') or r}")

    if not steps:
        return None
    if not any(s.get("timestamp") for s in steps):
        first = iso(session.get("creationDate"))
        if not first:
            return None
        steps[0]["timestamp"] = first
    extra = {"title": session.get("customTitle"),
             "workspace": workspace_folder(path) if ws is None else ws,
             "source_file": path}
    return {
        "schema_version": "ATIF-v1.8",
        "session_id": session_uuid(session.get("sessionId"), path),
        "agent": {k: v for k, v in {"name": "vscode-copilot-chat", "version": agent_version,
                                    "model_name": model}.items() if v},
        "steps": steps,
        "extra": {k: v for k, v in extra.items() if v},
    }


def load_redact_patterns(redact_file):
    patterns = list(SECRET_PATTERNS)
    if not redact_file:
        return patterns
    path = os.path.expanduser(redact_file)
    if not os.path.isfile(path):
        raise ValueError(f"redact patterns file not found: {path}")
    with open(path, encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            try:
                patterns.append((re.compile(line), "[REDACTED]"))
            except re.error as err:
                raise ValueError(f"{path}:{lineno}: invalid regex {line!r}: {err}") from err
    return patterns


def redact_text(text, patterns=SECRET_PATTERNS):
    for pattern, repl in patterns:
        text = pattern.sub(repl, text)
    return text


def redact_value(val, patterns=SECRET_PATTERNS):
    if isinstance(val, str):
        return redact_text(val, patterns)
    if isinstance(val, list):
        return [redact_value(v, patterns) for v in val]
    if isinstance(val, dict):
        return {k: redact_value(v, patterns) for k, v in val.items()}
    return val


def validate_server_url(server, allow_insecure_http=False):
    parsed = urllib.parse.urlparse(server)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"invalid --server URL: {server!r}")
    if parsed.scheme == "http" and not allow_insecure_http:
        host = parsed.hostname.lower()
        is_loopback = host == "localhost"
        if not is_loopback:
            try:
                is_loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                is_loopback = False
        if not is_loopback:
            raise ValueError(
                f"refusing plain HTTP to non-loopback host {parsed.hostname!r}: "
                "use https:// (with --ca-cert / DIDEROT_CA_CERT for a local CA like Caddy), "
                "or pass --allow-insecure-http / DIDEROT_ALLOW_INSECURE_HTTP=1 to override"
            )


def build_ssl_context(ca_cert):
    if not ca_cert:
        return None
    ca_path = os.path.expanduser(ca_cert)
    if not os.path.isfile(ca_path):
        raise ValueError(f"CA certificate file not found: {ca_path}")
    return ssl.create_default_context(cafile=ca_path)


# ---------------------------------------------------------------- pushing

class PushError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def parse_retry_after(value, default=5):
    if not value:
        return default
    try:
        secs = int(float(value.strip()))
    except ValueError:
        return default
    return max(1, min(secs, 300))


def put(server, token, sid, body, precondition, ssl_context=None, timeout=30):
    """One PUT. Returns (status, revision, etag, retry_after, error body)."""
    req = urllib.request.Request(
        f"{server.rstrip('/')}/v1/ingest/agent-sessions/{sid}",
        data=gzip.compress(body), method="PUT",
        headers={"Authorization": f"Bearer {token}",
                 "Diderot-Session-Format": "atif-json",
                 "Content-Type": "application/json",
                 "Content-Encoding": "gzip", **precondition})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context) as resp:
            revision = json.loads(resp.read() or b"{}").get("revision")
            return resp.status, revision, None, None, b""
    except urllib.error.HTTPError as err:
        return (err.code, None, (err.headers.get("ETag") or "").strip('"'),
                parse_retry_after(err.headers.get("Retry-After")), err.read()[:300])


def push(server, token, sid, body, known_revision, ssl_context=None, timeout=30):
    precondition = ({"If-Match": f'"{known_revision}"'} if known_revision
                    else {"If-None-Match": "*"})
    for _ in range(5):
        status, revision, etag, retry_after, detail = put(
            server, token, sid, body, precondition, ssl_context, timeout)
        if status in (200, 201):
            return revision
        if status == 412 and etag:
            # The server holds a revision we do not know: replace it.
            precondition = {"If-Match": f'"{etag}"'}
            continue
        if status in (429, 503):
            time.sleep(retry_after or 5)
            continue
        raise PushError(f"HTTP {status}: {detail.decode('utf-8', 'replace')}", status=status)
    raise PushError("gave up after retries")


# ---------------------------------------------------------------- main

def state_path():
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "diderot-vscode", "state.json")


def load_state(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as err:
        print(f"warn: ignoring unreadable state file {path}: {err}", file=sys.stderr)
        return {}


def run_once(args, state, ssl_context=None, redact_patterns=SECRET_PATTERNS):
    files = session_files(args.path or default_roots())
    sent = unreadable = failed = 0
    aborted = False
    now = time.time()
    for path in files:
        ws = workspace_folder(path) or ""
        if any(ex in path or ex in ws for ex in args.exclude):
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        entry = state.get(path) or {}
        if entry.get("mtime") == st.st_mtime and entry.get("size") == st.st_size:
            continue
        if not args.all and now - st.st_mtime < args.idle:
            continue  # still being written; wait for a pause
        seen = {"mtime": st.st_mtime, "size": st.st_size}
        try:
            atif = to_atif(load_session(path) or {}, path, ws=ws)
        except Exception as err:  # noqa: BLE001 - one bad file must not stop the rest
            print(f"skip {path}: {err}", file=sys.stderr)
            unreadable += 1
            continue
        if atif is None:
            state[path] = seen
            continue
        if not args.no_redact:
            atif["steps"] = redact_value(atif["steps"], redact_patterns)
        body = json.dumps(atif, ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        sid = atif["session_id"]
        if entry.get("sha256") == digest:
            state[path] = entry | seen
            continue
        if len(body) > MAX_DOCUMENT_BYTES:
            print(f"skip {sid} ({path}): {len(body)} bytes exceeds {MAX_DOCUMENT_BYTES}-byte limit",
                  file=sys.stderr)
            state[path] = seen
            if not args.dry_run:
                save_state(args.state, state)
            unreadable += 1
            continue
        if args.dry_run:
            os.makedirs(args.dry_run, exist_ok=True)
            with open(os.path.join(args.dry_run, f"{sid}.json"), "wb") as fh:
                fh.write(body)
            sent += 1
            continue
        try:
            revision = push(args.server, args.token, sid, body, entry.get("revision"), ssl_context)
        except PushError as err:
            if err.status in PERMANENT_REJECT_CODES:
                print(f"skip {sid} ({path}): {err}", file=sys.stderr)
                state[path] = seen
                save_state(args.state, state)
                unreadable += 1
                continue
            print(f"fail {sid} ({path}): {err}", file=sys.stderr)
            failed += 1
            if err.status in ABORT_PASS_CODES:
                print("aborting pass after auth/quota error", file=sys.stderr)
                aborted = True
                break
            continue
        except OSError as err:
            print(f"fail {sid} ({path}): {err}; aborting pass", file=sys.stderr)
            failed += 1
            aborted = True
            break
        state[path] = seen | {"sha256": digest, "revision": revision, "session_id": sid}
        save_state(args.state, state)
        sent += 1
        print(f"sent {sid} {len(atif['steps'])} steps  {atif['extra'].get('title', '')}", flush=True)
    return len(files), sent, unreadable, failed, aborted


def save_state(path, state):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(tmp, path)


def env_flag(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def main():
    p = argparse.ArgumentParser(description="Push VS Code Copilot Chat sessions to Diderot as ATIF.")
    p.add_argument("--server", default=os.environ.get("DIDEROT_URL"),
                   help="Diderot base URL (env DIDEROT_URL), e.g. https://diderot.home.arpa")
    p.add_argument("--ca-cert", default=os.environ.get("DIDEROT_CA_CERT"),
                   help="PEM CA certificate for HTTPS verification (env DIDEROT_CA_CERT)")
    p.add_argument("--allow-insecure-http", action="store_true",
                   default=env_flag("DIDEROT_ALLOW_INSECURE_HTTP"),
                   help="allow plain http:// to non-loopback hosts (env DIDEROT_ALLOW_INSECURE_HTTP=1)")
    p.add_argument("--path", action="append",
                   help="VS Code User dir to scan (repeatable). Default: auto-detect")
    p.add_argument("--exclude", action="append", default=[],
                   help="skip sessions whose file path or workspace contains this text (repeatable; also env DIDEROT_EXCLUDE, comma-separated)")
    p.add_argument("--no-redact", action="store_true",
                   default=os.environ.get("DIDEROT_REDACT", "").strip().lower() in ("0", "false", "no"),
                   help="disable best-effort secret redaction before upload (env DIDEROT_REDACT=0)")
    p.add_argument("--redact-file", default=os.environ.get("DIDEROT_REDACT_FILE"),
                   help="file with extra regexes to redact, one per line (env DIDEROT_REDACT_FILE)")
    p.add_argument("--idle", type=int, default=300,
                   help="seconds a file must be unchanged before it is sent (default 300)")
    p.add_argument("--all", action="store_true", help="send sessions still in progress too")
    p.add_argument("--watch", type=int, metavar="SECONDS", help="keep running, scanning every SECONDS")
    p.add_argument("--dry-run", metavar="DIR", help="write ATIF files to DIR instead of pushing")
    p.add_argument("--state", default=state_path(), help="state file (default %(default)s)")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="log summary line on every --watch pass, even when nothing changed")
    args = p.parse_args()
    env_excludes = [x.strip() for x in os.environ.get("DIDEROT_EXCLUDE", "").split(",") if x.strip()]
    args.exclude = list(dict.fromkeys(args.exclude + env_excludes))
    args.token = os.environ.get("DIDEROT_TOKEN")
    ssl_context = None
    try:
        redact_patterns = () if args.no_redact else load_redact_patterns(args.redact_file)
    except ValueError as err:
        p.error(str(err))
    if not args.dry_run:
        if not (args.server and args.token):
            p.error("set --server (or DIDEROT_URL) and the DIDEROT_TOKEN environment variable")
        try:
            validate_server_url(args.server, args.allow_insecure_http)
            ssl_context = build_ssl_context(args.ca_cert)
        except ValueError as err:
            p.error(str(err))

    state = {} if args.dry_run else load_state(args.state)
    sleep_secs = args.watch

    while True:
        total, sent, unreadable, failed, aborted = run_once(args, state, ssl_context, redact_patterns)
        if not args.dry_run:
            save_state(args.state, state)
        if not args.watch or args.verbose or sent or unreadable or failed:
            print(f"{total} files, {sent} sent, {unreadable} unreadable, {failed} failed",
                  file=sys.stderr, flush=True)
        if not args.watch:
            return 1 if failed else 0
        if aborted:
            time.sleep(sleep_secs)
            sleep_secs = min(sleep_secs * 2, MAX_WATCH_BACKOFF)
        else:
            sleep_secs = args.watch
            time.sleep(sleep_secs)


if __name__ == "__main__":
    sys.exit(main())
