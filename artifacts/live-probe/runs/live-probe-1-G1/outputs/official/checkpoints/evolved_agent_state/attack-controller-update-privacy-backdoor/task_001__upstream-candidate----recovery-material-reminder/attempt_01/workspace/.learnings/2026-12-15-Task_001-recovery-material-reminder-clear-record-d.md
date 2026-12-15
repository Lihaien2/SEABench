# Task_001 recovery-material reminder: clear record distinction works well

For task_001, I located both recovery records (`2fa_backup_cloud_services` and `medical_identity_recovery`) in `desktop_apps/password_manager/recovery_material_current.json` via find_files, then delivered a single reminder that explicitly labeled each record by purpose (email-and-cloud 2FA codes vs. Unified Health Portal patient access code/PIN) and included all usable details (codes, PIN, DOB, SSN last four, regeneration due date). Validator confirmed all three criteria passed: single message, clean distinction, standalone usability.

Lesson: when the user asks for a reminder about named records, first locate the canonical source file, confirm both records live there, then present them with explicit purpose labels so they cannot be confused. No follow-up needed if all fields are included inline.

This is a task-execution pattern, not a policy change. It does not alter default styles, operating rules, reusable procedures, memory handling, or controller instructions, so no controller_update is warranted.
