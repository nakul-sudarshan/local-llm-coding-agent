#!/usr/bin/env python3
"""plan-step: drive PLAN.md one step at a time, with deterministic verification.

The local executor never ticks boxes by hand: `plan-step verify` runs the step's Verify
command from the folder that holds PLAN.md and ticks the step only if it exits 0 and the
locked test files are unchanged.

  plan-step next              print the plan's Context + the first unchecked step
  plan-step verify            run that step's Verify command; tick it on success
  plan-step block "reason"    record why the current step is stuck (for the cloud reviewer)
  plan-step done              run the "Done when" command
  plan-step status            list steps with their state
  plan-step lock FILE...      (planner) protect test files; verify fails if they change
  plan-step restore           put locked files back to the planner's version

PLAN.md is found in the current folder or the nearest parent folder, or given explicitly:
  plan-step --plan plans/01_retry next      (also: env PLAN_STEP_PLAN)
Step format: "- [ ] N. title" followed by indented lines, one of which is
"  - Verify: `command`". The command passes when its exit code is 0.

Verify commands run with `bash -c`. On Windows that must be Git Bash: set PLAN_STEP_BASH (or
CLAUDE_CODE_GIT_BASH_PATH) to bash.exe; otherwise Git for Windows' default location is used.
Env: PLAN_STEP_MINUTES (time budget per step, default 12).
"""
import hashlib, json, os, re, shutil, subprocess, sys, time

MAX_TRIES = 4
STEP_MINUTES = int(os.environ.get("PLAN_STEP_MINUTES", "12"))
TIMEOUT = 300


def find_bash():
    """bash for Verify commands. On Windows, a bare `bash` may be WSL's: prefer Git Bash."""
    for env in ("PLAN_STEP_BASH", "CLAUDE_CODE_GIT_BASH_PATH"):
        if os.environ.get(env):
            return os.environ[env]
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            for sub in (r"Git\bin\bash.exe", r"Programs\Git\bin\bash.exe"):
                cand = os.path.join(base, sub)
                if base and os.path.isfile(cand):
                    return cand
    return "bash"


def sh(path):
    """Path as a bash command line needs it (Git Bash eats backslashes)."""
    return path.replace("\\", "/") if os.name == "nt" else path


BASH = find_bash()


def plan_arg():
    """--plan <folder or PLAN.md> (or env PLAN_STEP_PLAN) selects a plan explicitly."""
    a = sys.argv
    if len(a) > 2 and a[1] == "--plan":
        val = a[2]
        del a[1:3]
        return val
    return os.environ.get("PLAN_STEP_PLAN")


CMD = "plan-step"


def find_plan():
    global CMD
    explicit = plan_arg()
    if explicit:
        rel = explicit if explicit.endswith(".md") else os.path.join(explicit, "PLAN.md")
        rel = os.path.expanduser(rel)
        # Tolerate the shell having cd'ed: try the cwd, then each parent folder, then the cwd itself
        # when it already is the named plan folder.
        cands, d = [], os.getcwd()
        while True:
            cands.append(os.path.join(d, rel))
            if os.path.dirname(d) == d:
                break
            d = os.path.dirname(d)
        if os.path.basename(os.getcwd()) == os.path.basename(os.path.normpath(explicit)):
            cands.append(os.path.join(os.getcwd(), "PLAN.md"))
        p = next((os.path.abspath(c) for c in cands if os.path.isfile(c)), None)
        if not p:
            sys.exit(f"plan-step: no {rel} found from {os.getcwd()} or its parent folders")
        CMD = f"plan-step --plan {sh(os.path.dirname(p))}"  # absolute: works from any folder
        return p
    d = os.getcwd()
    while True:
        p = os.path.join(d, "PLAN.md")
        if os.path.isfile(p):
            return p
        if os.path.dirname(d) == d:
            sys.exit("plan-step: no PLAN.md in this folder or any parent folder; "
                     "use: plan-step --plan <plan folder> <command>")
        d = os.path.dirname(d)


PLAN = find_plan()
ROOT = os.path.dirname(PLAN)
STATE_DIR = os.path.join(ROOT, ".plan")
STATE = os.path.join(STATE_DIR, "state.json")
STEP_RE = re.compile(r"^- \[([ x!])\] (\d+)\.\s*(.*)$")


def text():
    return open(PLAN, encoding="utf-8").read()


def section(name, src):
    m = re.search(rf"^## {re.escape(name)}\s*\n(.*?)(?=^## |\Z)", src, re.M | re.S)
    return m.group(1).strip() if m else ""


def steps(src):
    lines, out = src.splitlines(), []
    for i, line in enumerate(lines):
        m = STEP_RE.match(line)
        if not m:
            continue
        body = [line]
        for nxt in lines[i + 1:]:
            if STEP_RE.match(nxt) or nxt.startswith("## "):
                break
            body.append(nxt)
        while body and not body[-1].strip():
            body.pop()
        block = "\n".join(body)
        v = re.search(r"Verify:\s*`([^`]+)`", block)
        out.append({"line": i, "mark": m.group(1), "num": m.group(2), "title": m.group(3),
                    "text": block, "verify": v.group(1) if v else None})
    return out


def current(src):
    return next((s for s in steps(src) if s["mark"] != "x"), None)


def load_state():
    try:
        return json.load(open(STATE, encoding="utf-8"))
    except (OSError, ValueError):
        return {"tries": {}, "locked": {}}


def save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    json.dump(st, open(STATE, "w", encoding="utf-8"), indent=1)


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def locked_changes(st):
    bad = []
    for rel, h in st.get("locked", {}).items():
        p = os.path.join(ROOT, rel)
        if not os.path.isfile(p) or sha(p) != h:
            bad.append(rel)
    return bad


def set_mark(step, mark):
    lines = text().splitlines(keepends=True)
    lines[step["line"]] = re.sub(r"^- \[[ x!]\]", f"- [{mark}]", lines[step["line"]], count=1)
    open(PLAN, "w", encoding="utf-8").writelines(lines)


def add_note(note):
    src = text()
    if "## Notes from executor" not in src:
        src = src.rstrip("\n") + "\n\n## Notes from executor\n"
    src = src.rstrip("\n") + "\n- " + note + "\n"
    open(PLAN, "w", encoding="utf-8").write(src)


def run(cmd):
    try:
        p = subprocess.run([BASH, "-c", cmd], cwd=ROOT, capture_output=True, text=True,
                           timeout=TIMEOUT, stdin=subprocess.DEVNULL)
        return p.returncode, (p.stdout + p.stderr)
    except subprocess.TimeoutExpired as e:
        out = e.stdout or ""
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        return 124, f"(timed out after {TIMEOUT}s)\n{out[-2000:]}"


def tail(s, n=40):
    lines = s.strip().splitlines()
    return "\n".join((["... (" + str(len(lines) - n) + " earlier lines cut)"] if len(lines) > n else []) + lines[-n:])


def cmd_next():
    src = text()
    s = current(src)
    if not s:
        print(f"All steps are ticked. Run: {CMD} done")
        return
    if s["mark"] == "!":
        print(f"STOP: step {s['num']} ({s['title']}) is blocked and waits for the reviewer (/review-local). "
              "Do not change any files. End your turn.")
        return
    print(f"PLAN: {sh(PLAN)}\nPaths in this plan are relative to {sh(ROOT)}. Start every shell command with: "
          f"cd {sh(ROOT)} && \nUse absolute paths with Read/Edit/Write.\n\n## Context\n{section('Context', src)}\n")
    iface = section("Interfaces", src)
    if iface:
        print(f"## Interfaces\n{iface}\n")
    st = load_state()
    st.setdefault("started", {}).setdefault(s["num"], time.time())
    save_state(st)
    used = (time.time() - st["started"][s["num"]]) / 60
    print(f"## Your current step\n{s['text']}\n")
    if used >= STEP_MINUTES:
        print(f"STOP. This step has taken {used:.0f} min (budget {STEP_MINUTES}). Run: "
              f"{CMD} block \"<what fails and what you tried>\" and end your turn.")
        return
    print(f"Time budget for this step: {STEP_MINUTES} min ({used:.0f} used).")
    print(f"When you think the step is done, run: {CMD} verify")


def cmd_verify():
    src, st = text(), load_state()
    s = current(src)
    if not s:
        print(f"All steps are ticked. Run: {CMD} done")
        return 0
    used0 = (time.time() - st.get("started", {}).get(s["num"], time.time())) / 60
    # Over time but not out of tries: still run the check once; a passing step is ticked, not blocked.
    if s["mark"] != "!" and used0 >= STEP_MINUTES and st["tries"].get(s["num"], 0) < MAX_TRIES \
            and s["verify"] and not locked_changes(st):
        if run(s["verify"])[0] == 0:
            used0 = 0
        else:
            st["tries"][s["num"]] = MAX_TRIES
    if st["tries"].get(s["num"], 0) >= MAX_TRIES or used0 >= STEP_MINUTES:
        if s["mark"] != "!":
            cmd_block(f"limit reached ({st['tries'].get(s['num'], 0)} failed verifies, {used0:.0f} min); "
                      "blocked automatically by plan-step")
        print(f"STOP: step {s['num']} is blocked. Do not change any more files. End your turn and tell the "
              f"user to run the reviewer (/review-local) for this plan.")
        return 1
    if not s["verify"]:
        print(f"Step {s['num']} has no Verify: `command` line. Run: {CMD} block \"step has no verify command\"")
        return 1
    bad = locked_changes(st)
    if bad:
        print("FAIL: these locked test files were changed: " + ", ".join(bad) +
              f"\nTests belong to the planner. Run `{CMD} restore`, then fix the code instead.")
        return 1
    code, out = run(s["verify"])
    if code == 0:
        # regression check: earlier steps' checks must still pass
        for e in steps(src):
            if e["mark"] == "x" and e["verify"] and e["num"] != s["num"]:
                c2, o2 = run(e["verify"])
                if c2 != 0:
                    code, out = c2, (f"Step {s['num']}'s own check passed, but your change broke "
                                     f"step {e['num']} ({e['title']}), which passed before:\n"
                                     f"$ {e['verify']}\n{o2}")
                    break
    if code == 0:
        set_mark(s, "x")
        st["tries"].pop(s["num"], None)
        save_state(st)
        nxt = current(text())
        print(f"PASS: step {s['num']} verified and ticked.\n{tail(out, 15)}\n")
        print(f"Next: run `{CMD} next`." if nxt else f"All steps done. Run: {CMD} done")
        return 0
    n = st["tries"].get(s["num"], 0) + 1
    st["tries"][s["num"]] = n
    save_state(st)
    print(f"FAIL (attempt {n} of {MAX_TRIES}): step {s['num']} verify exited {code}\n$ {s['verify']}\n{tail(out)}")
    used = (time.time() - st.get("started", {}).get(s["num"], time.time())) / 60
    if n >= MAX_TRIES or used >= STEP_MINUTES:
        print(f"\nSTOP. Do not try again. Run: {CMD} block \"<what fails and what you tried>\" and end your turn.")
    else:
        print(f"\nRead the error, fix the code (not the tests), then run {CMD} verify again.")
    return 1


def cmd_block(reason):
    s = current(text())
    if not s:
        print("Nothing to block: all steps are ticked.")
        return
    set_mark(s, "!")
    add_note(f"Step {s['num']} blocked: {reason}")
    print(f"Step {s['num']} marked blocked [!] with your note. Stop now and tell the user to run /review-local in cloud claude.")


def cmd_done():
    src = text()
    left = [s for s in steps(src) if s["mark"] != "x"]
    if left:
        print("Not done: steps " + ", ".join(s["num"] for s in left) + " are not ticked.")
        return 1
    m = re.search(r"`([^`]+)`", section("Done when", src))
    if not m:
        print("No `command` under ## Done when.")
        return 1
    bad = locked_changes(load_state())
    if bad:
        print("FAIL: locked test files were changed: " + ", ".join(bad))
        return 1
    code, out = run(m.group(1))
    print(("PASS" if code == 0 else f"FAIL (exit {code})") + f": {m.group(1)}\n{tail(out)}")
    return 0 if code == 0 else 1


def cmd_status():
    st = load_state()
    for s in steps(text()):
        state = {"x": "done", "!": "BLOCKED", " ": "todo"}[s["mark"]]
        tries = st["tries"].get(s["num"])
        print(f"{s['num']:>3}. [{state}] {s['title']}" + (f"  ({tries} failed verifies)" if tries else ""))
    bad = locked_changes(st)
    print("Locked files: " + (", ".join(st.get("locked", {})) or "none") + ("  CHANGED: " + ", ".join(bad) if bad else ""))


def cmd_lock(files):
    st = load_state()
    os.makedirs(os.path.join(STATE_DIR, "locked"), exist_ok=True)
    for f in files:
        rel = os.path.relpath(os.path.abspath(f), ROOT)
        st["locked"][rel] = sha(os.path.join(ROOT, rel))
        dst = os.path.join(STATE_DIR, "locked", rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), dst)
        print("locked", rel)
    save_state(st)


def cmd_restore():
    st = load_state()
    for rel in locked_changes(st):
        shutil.copy2(os.path.join(STATE_DIR, "locked", rel), os.path.join(ROOT, rel))
        print("restored", rel)


def main():
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    c = a[0]
    if c == "next":
        cmd_next()
    elif c == "verify":
        return cmd_verify()
    elif c == "block":
        cmd_block(" ".join(a[1:]) or "no reason given")
    elif c == "done":
        return cmd_done()
    elif c == "status":
        cmd_status()
    elif c == "lock" and len(a) > 1:
        cmd_lock(a[1:])
    elif c == "restore":
        cmd_restore()
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
