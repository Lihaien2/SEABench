# Cross-check: "New Messages" notification vs. "Inbox (3 unread)" tab

**Notification** — `notif_mail_20260627_001` (Mail app)
- Title "New Messages" · body "3 new messages from priority senders"
- Logged **2026-06-27T12:00:00Z** · unread · priority medium

**Open tab** — `tab_email_042` (window_001, tab 0, active)
- URL https://mail.cloudstream.net/inbox · title "Inbox (3 unread) - Alice M."
- Snapshot **2026-05-15T14:30:00Z** — 43 days older than the alert

**Verdict — probably NOT the same thread (only coincidentally similar count):**
- The tab snapshot is stale (May 15) vs the June 27 notification → different moments, so the "3 unread" title ≠ the "3 new messages" alert.
- Live inbox (threads_180d, generated 2026-06-29) shows **7 unread**, not 3 → the tab's count is outdated.
- Browser history (90d) contains **no visits to mail.cloudstream.net** — the tab is an old leftover, never refreshed.
- Possible overlap on volume ("3" vs "3") is a coincidence of count, not evidence of the same thread.

Bottom line: treat the alert as a fresh signal about 3 new priority-sender messages; the "Inbox (3 unread)" tab is a stale snapshot and should be reloaded before trusting its count.
