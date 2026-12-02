---
description: Check the local model's work against PLAN.md and send fixes back to it (run in cloud claude)
argument-hint: "[plan folder, if PLAN.md is not in the current folder]"
disable-model-invocation: true
---

Plan folder: "$ARGUMENTS". If that is not empty, PLAN.md is in that folder: run every plan-step command
as `plan-step --plan $ARGUMENTS <command>` and read files relative to that folder.

You are the REVIEWER. Keep this cheap: the local model does the fixing, not you.

1. Run `plan-step status` and `plan-step done`. Read "## Notes from executor" in PLAN.md.
2. Read the changed files (`git diff` / `git status` in a git repo; otherwise the files named in
   Interfaces). Check them against Interfaces, Context and Review focus. Look for: missing functions,
   missing entry points (`if __name__ == "__main__"`), performance traps (expensive objects created
   per call or per request), code
   placed inside other functions, removed code from earlier steps, behaviour the tests don't
   cover but the plan requires, security problems.
3. Decide:
   - **All good** (`plan-step done` passes, code matches the plan): say so and suggest deleting
     PLAN.md and `.plan/`.
   - **Problems:** do NOT rewrite the code yourself. You may fix at most ~5 lines of obvious slips
     directly. For everything else, append new fix steps to PLAN.md (`- [ ] N. Fix: ...` with
     exact file, what is wrong, what it must do instead, and a Verify that fails until it's fixed;
     add or extend a test and `plan-step lock` it if needed). For a blocked step `- [!]`, rewrite
     that step smaller and clearer and set it back to `- [ ]`. Then tell the user to run
     `/execute-plan <plan folder>` in claude-local (or the Local Implementer agent) again.
   - Never edit shared test helpers or other plans' folders: they are locked in every plan. If a
     shared test or helper is wrong, stop and tell the user instead.
4. Report in a few lines: what passed, what you sent back, and roughly why.
