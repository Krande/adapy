-- 072_report_tracker_logs.sql -- whether a feedback report's console lines and trace went to its issue.
--
-- Written by the server only (``ada.comms.rest.feedback_logs``), never taken from a request, which is why it
-- is neither in ``env`` nor in ``model``. NULL: the reporter was not told that they go there, as in every
-- report from before. Otherwise ``told`` is true when the reporter was told before sending while the admin's
-- setting was on, ``state`` is 'sending', 'attached' or 'not_attached', and ``reason`` says why not.

ALTER TABLE issue_reports ADD COLUMN IF NOT EXISTS tracker_logs JSONB;
