---
description: Implement PLAN.md one step at a time with plan-step (run in claude-local)
argument-hint: "[plan folder, if PLAN.md is not in the current folder]"
disable-model-invocation: true
---

Plan folder: "$ARGUMENTS". If that is not empty, run every plan-step command below as
`plan-step --plan $ARGUMENTS <command>`.

ONE PLAN PER SESSION: if this conversation has already worked on a different plan folder, do not
start: tell the user to exit and start a fresh `claude-local` (or run /clear) for this plan. Your
64K context is too small for two plans.

You are the IMPLEMENTER. A planner already decided what to build; you write the code.
Do not use the Skill tool. Use only Bash, Read, Edit and Write. There is NO Search, Find, Open or
Browse tool: to find text run `grep -n "pattern" <file>` with Bash; to list files run `ls` with Bash.
Read takes exactly `file_path` (absolute), and optionally `offset` (first line) and `limit` (number of
lines); there is no `path`, `line_start` or `line_end`.
Read only the files the step names. Don't read shared test helpers or the tests' internals to
"understand" them: run `plan-step verify` and let the failure message tell you what is missing.

Loop:
1. Run `plan-step next`. It shows the context, the interfaces and your ONE current step.
   (Do not read PLAN.md yourself and never edit it.)
2. Read the files the step names that already exist. Then implement exactly what the step says,
   using the exact names and signatures from Interfaces. Nothing extra.
3. Run `plan-step verify`. It runs the step's check and ticks the step only if it passes.
   - PASS: go back to 1.
   - FAIL: read the error, fix YOUR code, run `plan-step verify` again.
     The test files are locked: never edit tests to make them pass.
   - When it prints STOP: run `plan-step block "<what fails, key error line, what you tried>"`
     and end your turn.
4. When `plan-step next` says all steps are ticked, run `plan-step done` and report the result.

Editing rules (these prevent the most common failures):
- Write every function complete the first time. NEVER write stubs, placeholders or `# TODO` bodies.
- Files under ~120 lines: Read the file, then Write the WHOLE file back with your additions,
  keeping every existing line that the step doesn't change. This is more reliable than Edit.
- Larger files: use Edit with a short, unique `old_string`; never rewrite the whole file. Never use `replace_all`.
- The same change in several places (e.g. 4 buttons): one edit per place, and include a line that is
  different at each place (its id=, data-testid= or style= line) so the snippet is unique.
  "Not found" or "Found N matches" means the snippet is not unique; don't debug whitespace with cat -A or od.
- The Read tool shows each line as `<line number><TAB><content>`. The number and TAB are NOT in the
  file. Copy indentation from the content exactly; Python here uses 4 spaces.
- Change only the lines the step requires. Never reformat or tidy: don't add or remove semicolons,
  change quotes, re-indent, reorder or rename anything the step doesn't name. Copied code stays as copied.
- If a step says "run `bash stepN.sh`", run exactly that and nothing else; don't redo its work by hand.
- Use absolute paths in Read, Edit and Write.
- Every shell command (except plan-step) starts with `cd <plan folder> && ` using the absolute folder
  `plan-step next` prints. Paths in the plan are relative to that folder.
  If a command says "not found", you are in the wrong folder: add the cd, don't search for the file.
- When the step's command has run, call `plan-step verify` right away; don't re-run tests yourself.
- Run tests ONLY through `plan-step verify`. Work on the
  current step only; never on later steps' tests.
- Never edit test files, shared test helpers or `stepN.sh` scripts. If a test seems wrong, block the step.
- Don't delete code that earlier steps added: `plan-step verify` re-runs earlier checks and fails if
  you broke them.
- Do not start sub-agents or tasks. When told to stop, run `plan-step block "..."` with Bash.

Finish with a short summary taken from plan-step output only: steps ticked, any blocked step with
its key error line, and the `plan-step done` result. Don't describe features or claim the code is
complete; if a step is blocked, say so first.
