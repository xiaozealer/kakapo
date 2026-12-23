---
name: multi-step-plans
description: Stage a long job into approvable steps the user can follow.
when: the request needs several edits, checkpoints or approvals, or the user asks for a plan.
---
- Propose the steps with tools now rather than describing them in words. A plan in prose cannot be approved.
- Use named stages where the plan tool offers them. Group related edits into one stage and give every checkpoint the user asked for its own stage.
- Keep a stage list with `todo` for anything longer than two stages, and update it as stages finish.
- Read before you depend on a value: call the read, wait for its result, then choose the dependent arguments.
- After a stage is applied, the next stage is proposed again from the saved state. Check the outcome in the history before continuing; never assume an earlier stage was applied.
- If a stage fails or is refused, re-plan from what is saved now. Do not silently drop a requested stage or substitute a different goal; say what changed and ask if the result would differ from the request.
