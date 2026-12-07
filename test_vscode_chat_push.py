#!/usr/bin/env python3
"""Focused unit tests for vscode_chat_push.py (stdlib only)."""

import argparse
import gzip
import http.server
import json
import os
import tempfile
import threading
import unittest

import vscode_chat_push as m


class LoadSessionTests(unittest.TestCase):
    def test_jsonl_replay_and_partial_trailing_line(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "chat.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"kind": 0, "v": {"sessionId": "s1", "requests": [{"a": 1}, {"a": 2}]}}) + "\n")
                fh.write(json.dumps({"kind": 1, "k": ["customTitle"], "v": "Initial"}) + "\n")
                fh.write(json.dumps({"kind": 2, "k": ["requests"], "i": 1, "v": [{"a": 3}]}) + "\n")
                fh.write('{"kind": 1, "k": ["customTitle"], "v": "trun')  # incomplete line without \n
            doc = m.load_session(path)
            self.assertEqual(doc["customTitle"], "Initial")
            self.assertEqual(doc["requests"], [{"a": 1}, {"a": 3}])


class ToAtifTests(unittest.TestCase):
    def test_duplicate_call_ids_and_prompt_tsx_flattening(self):
        session = {
            "sessionId": "11111111-1111-1111-1111-111111111111",
            "creationDate": 1700000000000,
            "customTitle": "Test chat",
            "requests": [{
                "requestId": "req-1",
                "modelId": "copilot/claude-sonnet-4.5",
                "message": {"text": "check file"},
                "result": {"metadata": {
                    "toolCallRounds": [{
                        "id": "rnd-1",
                        "response": "Checking.",
                        "thinking": {"text": "Let me read it."},
                        "toolCalls": [
                            {"id": "dup", "name": "read_file", "arguments": '{"path":"a.py"}'},
                            {"id": "dup", "name": "read_file", "arguments": "raw-arg"},
                        ],
                    }],
                    "toolCallResults": {
                        "dup": {"content": [{"value": {"node": {"children": [{"text": "hello "}, {"text": "world"}]}}}]},
                    },
                }},
            }],
        }
        atif = m.to_atif(session, "/tmp/chat.json", ws="file:///proj")
        self.assertEqual(atif["session_id"], "11111111-1111-1111-1111-111111111111")
        self.assertEqual(atif["agent"]["model_name"], "claude-sonnet-4.5")
        self.assertEqual(atif["extra"]["workspace"], "file:///proj")
        # Timestamp fell back to creationDate on step 1
        self.assertTrue(atif["steps"][0]["timestamp"].endswith("Z"))
        agent_step = atif["steps"][1]
        self.assertEqual([c["tool_call_id"] for c in agent_step["tool_calls"]], ["dup", "dup'"])
        self.assertEqual(agent_step["tool_calls"][1]["arguments"], {"input": "raw-arg"})
        self.assertEqual(agent_step["observation"]["results"][0]["content"], "hello world")

    def test_fallback_response_without_rounds(self):
        session = {
            "sessionId": "non-uuid-id",
            "creationDate": 1700000000000,
            "requests": [{
                "requestId": "req-1",
                "message": {"text": "hi"},
                "response": [
                    {"kind": "thinking", "value": "hmm"},
                    {"value": "hello there"},
                ],
            }],
        }
        atif = m.to_atif(session, "/tmp/chat.json", ws="")
        self.assertRegex(atif["session_id"], m.UUID_RE)
        self.assertEqual(atif["steps"][1]["message"], "hello there")
        self.assertEqual(atif["steps"][1]["reasoning_content"], "hmm")


class SecurityAndRedactionTests(unittest.TestCase):
    def test_validate_server_url(self):
        for ok in ("https://diderot.home.arpa", "http://localhost:9091", "http://127.0.0.1:9091"):
            m.validate_server_url(ok, False)
        with self.assertRaises(ValueError):
            m.validate_server_url("http://192.168.1.10:9091", False)
        m.validate_server_url("http://192.168.1.10:9091", True)

    def test_builtin_and_custom_redaction(self):
        self.assertEqual(
            m.redact_text("Server=sql01;Database=app;Password=MySecret99;Encrypt=True;"),
            "Server=sql01;Database=app;Password=[REDACTED];Encrypt=True;",
        )
        self.assertEqual(
            m.redact_text("https://a.blob.core.windows.net/c/b?sv=2022&sig=AbCdEfGhIjKlMnOpQrStUvWxYz0123456789%3D"),
            "https://a.blob.core.windows.net/c/b?sv=2022&sig=[REDACTED]",
        )
        self.assertEqual(m.redact_text("abc8Q~abcdefghijklmnopqrstuvwxyz123456"), "[REDACTED]")
        self.assertEqual(m.redact_text("Server=sql01;Trusted_Connection=True;"), "Server=sql01;Trusted_Connection=True;")

        with tempfile.TemporaryDirectory() as td:
            rf = os.path.join(td, "redact.txt")
            with open(rf, "w", encoding="utf-8") as fh:
                fh.write("# custom\n\\bCORP_[0-9]{6}\\b\n")
            pats = m.load_redact_patterns(rf)
            self.assertEqual(m.redact_text("id CORP_123456 end", pats), "id [REDACTED] end")


class PushAndRunOnceTests(unittest.TestCase):
    def test_push_412_recovery_and_run_once_semantics(self):
        store = {}
        forced = {}
        seen_sids = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_PUT(self):
                sid = self.path.rsplit("/", 1)[1]
                raw = gzip.decompress(self.rfile.read(int(self.headers["Content-Length"])))
                json.loads(raw)
                seen_sids.append(sid)
                if sid in forced:
                    code = forced.pop(sid)
                    self.send_response(code)
                    self.end_headers()
                    return
                cur = store.get(sid)
                if self.headers.get("If-None-Match") == "*" and cur:
                    self.send_response(412)
                    self.send_header("ETag", f'"{cur}"')
                    self.end_headers()
                    return
                rev = f"hmac-sha256:rev{len(seen_sids)}"
                store[sid] = rev
                body = json.dumps({"revision": rev}).encode()
                self.send_response(200 if cur else 201)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                cs = os.path.join(td, "workspaceStorage", "w1", "chatSessions")
                os.makedirs(cs)
                sids = [
                    "11111111-1111-1111-1111-111111111111",
                    "22222222-2222-2222-2222-222222222222",
                    "33333333-3333-3333-3333-333333333333",
                ]
                for s in sids:
                    with open(os.path.join(cs, f"{s}.json"), "w", encoding="utf-8") as fh:
                        json.dump({
                            "sessionId": s, "creationDate": 1700000000000,
                            "requests": [{"requestId": "r1", "timestamp": 1700000000000,
                                          "message": {"text": "hi"}, "response": [{"value": "ok"}]}],
                        }, fh)
                sp = os.path.join(td, "state.json")
                args = argparse.Namespace(
                    server=f"http://127.0.0.1:{port}", token="tok", path=[td], exclude=[],
                    idle=0, all=True, dry_run=None, state=sp, no_redact=False, verbose=False,
                )
                # Pre-populate sids[0] on server to trigger 412 recovery
                store[sids[0]] = "hmac-sha256:existing"
                forced[sids[1]] = 413  # permanent skip
                forced[sids[2]] = 401  # abort pass

                state = {}
                total, sent, unreadable, failed, aborted = m.run_once(args, state)
                self.assertEqual((total, sent, unreadable, failed, aborted), (3, 1, 1, 1, True))
                saved = m.load_state(sp)
                self.assertEqual(len(saved), 2)

                # Pass 2: sids[0] & sids[1] skipped; sids[2] succeeds
                seen_sids.clear()
                total, sent, unreadable, failed, aborted = m.run_once(args, saved)
                self.assertEqual(seen_sids, [sids[2]])
                self.assertEqual((sent, unreadable, failed, aborted), (1, 0, 0, False))
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
