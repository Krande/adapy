"""The server's own failures (:mod:`ada.comms.rest.failures`) in the issue tracker, through the
issue bot of the audit rows: its target, claims, fingerprint line and retries. One issue per
fingerprint; when the failure happens again the numbers in its body are brought up to date, at most
every ``db.failures.ISSUE_UPDATE_S``, and a closed issue is reopened.

The text is made from the stored fields alone, so nothing personal can be in it. The server's
instance name is left out: it is for the admin list."""

from __future__ import annotations

import re

from ada.config import logger

from . import db as db_module
from . import issue_client
from .audit_issue import SERVER_LABEL, sync_failure_issue
from .failures import SERVER_DEATH

#: Failures synced per turn of the bot.
BATCH = 10

_FACTS_START = "<!-- ada-failure:start -->"
_FACTS_END = "<!-- ada-failure:end -->"
_FACTS = re.compile(re.escape(_FACTS_START) + ".*?" + re.escape(_FACTS_END), re.S)


def _where(row: dict) -> str:
    return f"{row['method']} {row['route']}"


def title(row: dict) -> str:
    if row["kind"] == SERVER_DEATH:
        what = f"died while answering {_where(row)}" if row["route"] else "died"
    else:
        what = f"{_where(row)} failed with {row['status']}" + (f" ({row['exc_type']})" if row["exc_type"] else "")
    return f"server: {what} [{row['fp']}]"


def facts(row: dict) -> str:
    """What is known of a failure, as a block that is replaced as a whole."""
    lines = []
    if row["kind"] == SERVER_DEATH:
        lines.append("**The server went silent without being told to stop** (killed, out of memory or crashed).")
        if row["rss_kb"]:
            lines.append(f"- Last memory reading: {row['rss_kb'] / 1024:.0f} MB")
        if row["in_flight"]:
            lines.append("- Requests in progress at its last heartbeat:")
            lines += [f"  - `{label}` × {n}" for label, n in row["in_flight"].items()]
        else:
            lines.append("- No request was in progress at its last heartbeat.")
    else:
        lines.append(f"**A route failed:** `{_where(row)}`, status {row['status']}")
        if row["exc_type"]:
            lines.append(f"- Exception: `{row['exc_type']}`")
        if row["frames"]:
            lines.append("- Our frames, outermost first:")
            lines += [f"  - `{f}`" for f in row["frames"]]
    lines.append(f"- Version: `{row['version']}`")
    seen = f"- Seen {row['count']} time{'s' if row['count'] != 1 else ''}"
    if row["users"]:
        seen += f", by about {row['users']} user{'s' if row['users'] != 1 else ''}"
    lines.append(f"{seen}; first {row['first_seen']}, last {row['last_seen']}")
    return "\n".join([_FACTS_START, *lines, _FACTS_END])


def body(row: dict, admin_link: str | None) -> str:
    link = f"\n\n[Admin issues panel]({admin_link}) (admin sign-in required)" if admin_link else ""
    return (
        f"**Fingerprint:** `{row['fp']}`\n\n{facts(row)}{link}\n\n---\n"
        "_Auto-opened by the ada-py issue bot. The numbers are brought up to date when the failure "
        "happens again, at most every few hours. Close the issue when it is fixed; it is reopened if "
        "the failure comes back, unless it was closed as not planned._"
    )


def with_facts(old: str, row: dict) -> str:
    if _FACTS.search(old):
        return _FACTS.sub(lambda _m: facts(row), old, count=1)
    return old.rstrip() + "\n\n" + facts(row)


async def post_failures(pool) -> None:
    """One turn of the bot over the failures that wait. Without a tracker nothing is claimed, so
    they are posted once there is one."""
    from .routes.admin_audit_perf import (
        _admin_issues_link,
        _issue_claims,
        claim_kept,
        load_issue_target_config,
    )

    cfg = await load_issue_target_config(pool)
    if cfg is None:
        return
    for _ in range(BATCH):
        row = await db_module.claim_failure_for_issue_bot(pool)
        if row is None:
            return
        fp = row["fp"]
        async with claim_kept(pool, "failures", fp):
            try:
                client = issue_client.build_client(
                    cfg["kind"], repo=cfg["repo"], token=cfg["token"], base_url=cfg["base_url"]
                )
                outcome, issue = await sync_failure_issue(
                    client,
                    fp=fp,
                    title=title(row),
                    body=body(row, await _admin_issues_link(pool)),
                    update_body=lambda old, row=row: with_facts(old, row),
                    reopened="**Reopened: this failure happened again after the issue was closed.**\n\n" + facts(row),
                    labels=[SERVER_LABEL],
                    claims=_issue_claims(pool, cfg),
                )
            except Exception as exc:  # noqa: BLE001 - recorded on the row
                logger.warning("issue-bot: failure %s could not be posted (%s)", fp, type(exc).__name__)
                again = issue_client.worth_retrying(exc)
                await db_module.mark_failure_issue_bot(pool, row, status="failed", error=str(exc)[:500], retry=again)
                if again:
                    return  # the tracker is away for the others too
                continue
            await db_module.mark_failure_issue_bot(
                pool,
                row,
                status="done",
                error="its issue was closed as not planned" if outcome == "suppressed" else None,
                issue_number=issue.number,
                issue_url=issue.html_url,
            )
            logger.info("issue-bot: failure %s: %s", fp, outcome)
