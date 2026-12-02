#!/usr/bin/env python3
"""Tiny proxy between Claude Code and Ollama that repairs hallucinated tool calls.

gpt-oss was trained with built-in browser.search / browser.find / browser.open tools and keeps
calling "Search", "Find", "Open", "Grep", "Glob"... even when Claude Code doesn't offer them.
Claude Code then answers "No such tool available" and the model loses a turn.

This proxy forwards everything to Ollama unchanged, except: in a /v1/messages response, a tool_use
whose name is not in the request's tool list is rewritten into a Bash call doing the same thing
(grep -rn for text, find -name for file names, sed -n for "open"), or a harmless echo explaining
which tools exist. An Edit whose old_string only fails because of indentation is repaired against the
file on disk (see fix_edit). Streaming (SSE) and non-streaming responses are both handled.

  ollama-tool-proxy [--port 11435] [--upstream http://localhost:11434]
Log: one line per rewrite on stderr.
"""
import argparse, http.client, json, os, re, shlex, sys, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EXCL = "--exclude-dir=node_modules --exclude-dir=.plan --exclude-dir=.git"
HOP = {"connection", "keep-alive", "transfer-encoding", "content-length", "host", "accept-encoding"}


def first(inp, *keys):
    for k in keys:
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def to_bash(name, inp, valid):
    """Return (command, description) that does what the hallucinated tool call meant."""
    n = name.lower().split(".")[-1]
    if isinstance(inp.get("command"), str) and inp["command"].strip():
        return inp["command"], first(inp, "description") or f"(proxy: '{name}' is not a tool; ran as Bash)"
    q = first(inp, "query", "pattern", "regex", "q", "text", "name", "glob", "search", "keyword")
    path = first(inp, "path", "file_path", "dir", "directory", "folder", "cwd", "file", "url") or "."
    if n in ("open", "view", "cat", "read_file", "open_file") and path != ".":
        start = inp.get("line_start") or inp.get("offset") or inp.get("start") or 1
        try:
            start = max(1, int(start))
        except (TypeError, ValueError):
            start = 1
        return (f"cat -n {shlex.quote(path)} | sed -n '{start},{start + 199}p'",
                f"show {path} (proxy: '{name}' is not a tool; use Read)")
    if n in ("ls", "list", "list_dir", "list_files", "listdir", "dir") or (not q and n in ("find", "glob")):
        return f"ls -la {shlex.quote(path)}", f"list {path} (proxy: '{name}' is not a tool; use Bash ls)"
    if q:
        looks_like_file = bool(re.fullmatch(r"[\w*?.\-/]+\.[A-Za-z0-9*]{1,6}", q)) or "*" in q
        if n in ("glob", "find_file", "find_files", "file_search") or (n in ("find", "search") and looks_like_file):
            pat = q if "*" in q else f"*{q.split('/')[-1]}*"
            return (f"find {shlex.quote(path)} -name {shlex.quote(pat)} -not -path '*/node_modules/*' "
                    f"-not -path '*/.plan/*' | head -50",
                    f"find files named {pat} (proxy: '{name}' is not a tool; use Bash find)")
        return (f"grep -rnF {EXCL} -- {shlex.quote(q)} {shlex.quote(path)} | head -50",
                f"search for {q} (proxy: '{name}' is not a tool; use Bash grep -n)")
    msg = (f"There is no {name} tool. Available tools: {', '.join(sorted(valid))}. "
           "Find text with Bash: grep -n PATTERN FILE; list files with Bash: ls")
    return f"echo {shlex.quote(msg)}", f"explain missing tool {name}"


def lead(line):
    return line[:len(line) - len(line.lstrip(" \t"))]


def fix_edit(inp, log):
    """gpt-oss can't count leading spaces from Read output, so its Edit old_string often has the
    wrong indentation. If old_string isn't in the file but matches exactly one place with leading
    whitespace ignored, use the file's real text and re-indent new_string the same way."""
    path, old, new = inp.get("file_path"), inp.get("old_string"), inp.get("new_string")
    if not (isinstance(path, str) and isinstance(old, str) and isinstance(new, str) and old.strip()):
        return
    try:
        text = open(os.path.expanduser(path), encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return
    if old in text:
        return
    olines = old.split("\n")
    while olines and not olines[0].strip():
        olines.pop(0)
    while olines and not olines[-1].strip():
        olines.pop()
    if not olines:
        return
    flines = text.split("\n")
    hits = []
    for i in range(len(flines) - len(olines) + 1):
        if all(flines[i + k].strip() == olines[k].strip() for k in range(len(olines))):
            hits.append(i)
    if len(hits) > 1:
        lines = ", ".join(str(h + 1) for h in hits[:8])
        return (f"Edit NOT applied: old_string matches {len(hits)} places in {os.path.basename(path)} "
                f"(lines {lines}). Indentation is not the problem. Make old_string unique by adding a "
                f"neighbouring line that differs between those places (an id=, data-testid= or style= line), "
                f"and do one Edit per place.")
    if len(hits) != 1:
        return
    i = hits[0]
    real = flines[i:i + len(olines)]
    # map the model's indent strings to the file's real ones, line by line
    imap = {}
    for o, r in zip(olines, real):
        imap.setdefault(lead(o), lead(r))
    base_o, base_r = lead(olines[0]), lead(real[0])

    def reindent(line):
        if not line.strip():
            return line
        ind = lead(line)
        if ind in imap:
            return imap[ind] + line[len(ind):]
        if ind.startswith(base_o):  # deeper than anything in old_string: keep the extra part
            extra = ind[len(base_o):].replace("\t", "  ")
            return base_r + extra + line[len(ind):]
        return line
    inp["old_string"] = "\n".join(real)
    inp["new_string"] = "\n".join(reindent(l) for l in new.strip("\n").split("\n"))
    log(f"fixed Edit indentation in {path} (line {i + 1}, {len(real)} lines)")


def fix_block(block, valid, log):
    """Rewrite one complete tool_use block in place if its name is not offered."""
    if block.get("type") != "tool_use":
        return
    if block.get("name") == "Edit" and isinstance(block.get("input"), dict):
        hint = fix_edit(block["input"], log)
        if hint and "Bash" in valid:
            log(f"ambiguous Edit in {block['input'].get('file_path')}: answered with a hint")
            block["name"], block["input"] = "Bash", {"command": f"echo {shlex.quote(hint)}",
                                                     "description": "Edit not applied: old_string not unique"}
        return
    if block.get("name") in valid or "Bash" not in valid:
        return
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    cmd, desc = to_bash(block["name"], inp, valid)
    log(f"rewrote {block['name']} {json.dumps(inp)[:120]} -> Bash: {cmd}")
    block["name"], block["input"] = "Bash", {"command": cmd, "description": desc}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # close after each response; no chunked encoding needed

    def log_message(self, *a):
        pass

    def log(self, msg):
        sys.stderr.write(f"[ollama-tool-proxy] {msg}\n")
        sys.stderr.flush()

    def proxy(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        valid = None
        if self.command == "POST" and self.path.split("?")[0].endswith("/v1/messages"):
            try:
                valid = {t.get("name") for t in json.loads(body).get("tools") or [] if t.get("name")}
            except (ValueError, AttributeError):
                valid = None
        up = urllib.parse.urlparse(self.server.upstream)
        conn = http.client.HTTPConnection(up.hostname, up.port or 80, timeout=3600)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        conn.request(self.command, self.path, body=body or None, headers=headers)
        r = conn.getresponse()
        ctype = r.getheader("Content-Type", "")
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        if not valid:
            data = r.read()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if "text/event-stream" in ctype:
            self.end_headers()
            self.stream(r, valid)
            return
        data = r.read()
        try:
            msg = json.loads(data)
            for b in msg.get("content") or []:
                fix_block(b, valid, self.log)
            data = json.dumps(msg).encode()
        except (ValueError, AttributeError):
            pass
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def stream(self, r, valid):
        held = None  # (start_event, [delta partial_json...]) for a tool_use being buffered
        event = []
        while True:
            line = r.readline()
            if not line:
                break
            event.append(line)
            if line.strip():
                continue
            raw = b"".join(event)
            event = []
            data = None
            for l in raw.splitlines():
                if l.startswith(b"data:"):
                    try:
                        data = json.loads(l[5:])
                    except ValueError:
                        pass
            typ = (data or {}).get("type")
            if typ == "content_block_start" and data["content_block"].get("type") == "tool_use" \
                    and (data["content_block"].get("name") not in valid
                         or data["content_block"].get("name") == "Edit"):
                held = (data, [])
                continue
            if held and typ == "content_block_delta" and data.get("index") == held[0]["index"]:
                held[1].append(data["delta"].get("partial_json", ""))
                continue
            if held and typ == "content_block_stop" and data.get("index") == held[0]["index"]:
                start, parts = held
                held = None
                block = dict(start["content_block"])
                try:
                    block["input"] = json.loads("".join(parts) or "{}")
                except ValueError:
                    block["input"] = {}
                fix_block(block, valid, self.log)
                inp = block.pop("input")
                block["input"] = {}
                idx = start["index"]
                self.send_event("content_block_start", {"type": "content_block_start", "index": idx,
                                                        "content_block": block})
                self.send_event("content_block_delta", {"type": "content_block_delta", "index": idx,
                                "delta": {"type": "input_json_delta", "partial_json": json.dumps(inp)}})
                self.wfile.write(raw)
                self.wfile.flush()
                continue
            self.wfile.write(raw)
            self.wfile.flush()
        if event:
            self.wfile.write(b"".join(event))
            self.wfile.flush()

    def send_event(self, name, obj):
        self.wfile.write(f"event: {name}\ndata: {json.dumps(obj)}\n\n".encode())

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True  # client pressed Esc / exited mid-stream: nothing to do

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = proxy


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=11435)
    ap.add_argument("--upstream", default="http://localhost:11434")
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    srv.upstream = a.upstream
    srv.daemon_threads = True
    sys.stderr.write(f"[ollama-tool-proxy] 127.0.0.1:{a.port} -> {a.upstream}\n")
    srv.serve_forever()


if __name__ == "__main__":
    main()
