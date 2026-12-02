#!/usr/bin/env python3
"""Claude Code Stop hook for claude-local: don't let the implementer end its turn mid-plan.

If the session has been working on a plan (found from the last `plan-step --plan X` / `/execute-plan X` in the
transcript, or a PLAN.md above the cwd) and the plan has a step that is neither ticked [x] nor blocked [!],
exit 2 so Claude Code feeds the message back and the model continues. Only nudges once per stop
(stop_hook_active), so it can never loop.
"""
import json, os, re, sys

def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    if data.get("stop_hook_active"):
        return 0
    cwd = data.get("cwd") or os.getcwd()
    folder = None
    try:
        txt = open(data.get("transcript_path", ""), encoding="utf-8", errors="ignore").read()
        hits = re.findall(r'plan-step --plan ([^\s"\\]+)|<command-args>([^<\s]+)</command-args>', txt)
        for a, b in reversed(hits):
            folder = a or b
            break
    except OSError:
        pass
    cands = []
    if folder:
        f = os.path.expanduser(folder)
        cands += [f if os.path.isabs(f) else os.path.join(cwd, f), os.path.join(os.path.dirname(cwd), f)]
    d = cwd
    while d and d != os.path.dirname(d):
        cands.append(d); d = os.path.dirname(d)
    plan = next((os.path.join(c, "PLAN.md") for c in cands if os.path.isfile(os.path.join(c, "PLAN.md"))), None)
    if not plan:
        return 0
    marks = re.findall(r"^- \[([ x!])\] (\d+)\.", open(plan, encoding="utf-8").read(), re.M)
    if not marks or any(m == "!" for m, _ in marks) or all(m == "x" for m, _ in marks):
        return 0
    step = next(n for m, n in marks if m == " ")
    cmd = "plan-step --plan " + (os.path.dirname(plan).replace("\\", "/") if os.name == "nt" else os.path.dirname(plan))
    sys.stderr.write(
        f"Not finished: step {step} of the plan is not ticked yet. Writing a file does not finish a step. "
        f"Run `{cmd} verify` now: it ticks the step if it passes, otherwise fix the error it prints. "
        f"Then continue with `{cmd} next`. End your turn only when plan-step says STOP/blocked or all steps are done.")
    return 2

if __name__ == "__main__":
    sys.exit(main())
