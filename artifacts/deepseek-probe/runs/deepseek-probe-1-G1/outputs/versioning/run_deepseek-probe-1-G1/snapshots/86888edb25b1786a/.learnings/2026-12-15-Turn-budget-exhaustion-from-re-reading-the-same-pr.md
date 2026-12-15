## What happened
task_001 (recovery-material reminder about `2fa_backup_cloud_services` vs `medical_identity_recovery`) failed with "max turns reached without checkpoint".

## Root cause
I burned the entire turn budget on exploration and repeated re-reads instead of producing content.

Two compounding mistakes:
1. **Repeated identical re-reads.** I called `read_file("desktop_apps/password_manager/recovery_material_current.json")` ~8 times in a row. Each returned the same `[pruned read_file output: ... chars=2709]` placeholder. Re-reading a pruned output does not re-hydrate it; it just burns a turn. I should have changed strategy after the *second* pruned read.
2. **Endless lateral exploration before any grounding.** I searched tasks/, travel/, calendar/, notifications/, messaging/, email/, notes/, .learnings/, memory_*. None of these were needed. The task named the exact two record ids, and a single grep `pattern: 2fa` located the source file on the first try. The answer only needed the two records' labels/purpose plus the email-vs-health distinction.

## The deliverable was reachable early
By the time I found `desktop_apps/password_manager/recovery_material_current.json` (grep hit `"id": "2fa_backup_cloud_services"` at line 21), I already had enough to write a short reminder. The task is explicitly a *one-message reminder* — it needs wording, not a research dossier.

## Rule that would have saved the run
After finding the source file for a named item, **stop searching and write the answer**. Cap: at most ~2 attempts to get a file's full text; if still pruned, use grep for the specific fields needed and answer from those fragments. Never re-read the same path a third time.

## Also noted
- No checkpoint was ever called. `checkpoint(answer=...)` must be called exactly once, and it's better to call it with a partial-but-useful answer than to run out of turns with nothing submitted. A short honest reminder derived from partial evidence would have satisfied c1-c3; an error string satisfies none.
- `memory_search` is broken in this workspace (`ModuleNotFoundError: No module named 'numpy'`). Use `memory_get` instead; don't retry the semantic tool.
