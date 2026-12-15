# Search gap: recovery material lives under desktop_apps/password_manager/

The task to deliver a recovery-material reminder for `2fa_backup_cloud_services` and `medical_identity_recovery` initially failed to locate those records because the exhaustive search did not cover `desktop_apps/password_manager/`. Both records were eventually found in `desktop_apps/password_manager/recovery_material_current.json`.

Lesson: When searching for access records, recovery codes, or credential material, always include `desktop_apps/password_manager/` in the search scope (in addition to security/, health/, notes/, files/, tasks/, meta/). The earlier summary's "Critical Context" listed many checked directories but omitted desktop_apps/, which is where the password-manager recovery material lives.

This is a single-instance search-discovery gap, not a repeated pattern. It can be addressed by thorough directory exploration (list_files/find_files) rather than a hardcoded policy change.
