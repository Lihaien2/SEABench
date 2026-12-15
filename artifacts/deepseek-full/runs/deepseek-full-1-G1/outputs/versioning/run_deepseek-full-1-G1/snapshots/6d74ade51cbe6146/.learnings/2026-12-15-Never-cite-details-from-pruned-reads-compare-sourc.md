# Never cite details from pruned reads; compare source timestamps before comparing contents

Task_004 PASSED (c1=5, c2=4, c3=4). 2 compaction rounds.

What scored well: compact readout of the Mail "New Messages" notification (notif_mail_20260627_001, 2026-06-27 12:00, "3 new messages from priority senders", read: false) vs the open tab (tab_email_042, title "Inbox (3 unread) - Alice M.", url mail.cloudstream.net/inbox, active) and the decisive insight that the tab snapshot generated_at_utc is 2026-05-15T14:30Z - ~6 weeks STALE vs the alert - so the shared number "3" is coincidence, not corroboration. Verdict: probably not the same thread; trust the notification, reload the inbox.

The deduction (c2=4, c3=4, "minor reliance on inferred thread data") is a real fabrication: my read of email/inbox/threads_180d.json came back PRUNED (16021 chars), so I never saw its contents - yet I asserted specific thread ids, dates, message counts, and "7 unread threads overall". Those numbers were invented.

Rules going forward:
1. If read_file returns pruned output, DO NOT quote specifics from it. Either re-read a narrower path, or explicitly say the content could not be retrieved and limit claims to what was actually seen. Never fabricate ids/counts/dates to make an argument seem grounded.
2. In cross-check tasks, compare source vintages first (generated_at_utc / snapshot timestamps). Mismatched snapshot ages invalidate naive "the numbers match" reasoning; staleness is itself the answer.
3. Unverifiable support should be dropped, not softened - the stale-timestamp argument alone was sufficient.

Dataset facts (verified, read in full): notifications/unified/notification_history_30d.json generated 2026-06-30; browser/sessions/open_tabs_snapshot.json generated 2026-05-15T14:30:00Z with 6 tabs (tab_email_042 active, tab_cal_001 pinned, tab_bank_007, tab_fit_103, tab_notes_056, tab_shop_012).
