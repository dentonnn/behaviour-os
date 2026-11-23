from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

from behaviour_os.errors import CorosUnavailable, OperationalBlocker
from behaviour_os.timeutil import HKT, UTC, cutoff_at, iso_date, local_date_of, utc_iso


class Scheduler:
    """Durable due work; all behavioural rules stay in the engine."""

    def __init__(self, engine) -> None:
        self.engine = engine

    def _now(self):
        return self.engine._now()

    def tick(self) -> dict[str, Any]:
        now = self._now()
        with self.engine.repo.transaction() as conn:
            self._enqueue(conn, now)
        ran = self._run_due(now)
        return {
            "ok": True,
            "now": utc_iso(now),
            "ran": ran,
            "next_action": self.engine.operator_review_guidance()
            or "Due work is durable; the next tick resumes from the queue.",
        }

    def _enqueue(self, conn, now) -> None:
        today = local_date_of(now)
        local_now = now.astimezone(HKT)
        slot = local_now.replace(
            minute=(local_now.minute // 15) * 15, second=0, microsecond=0
        )
        self._insert_job(conn, f"ingest:{slot:%Y%m%dT%H%M}", "INGEST", today, slot)
        reminder_due = datetime.combine(today, time(20, 0), tzinfo=HKT).astimezone(UTC)
        self._insert_job(
            conn, f"reminder:{iso_date(today)}", "REMINDER", today, reminder_due
        )
        final_due = datetime.combine(today, time(23, 45), tzinfo=HKT).astimezone(UTC)
        self._insert_job(
            conn, f"final_poll:{iso_date(today)}", "FINAL_POLL", today, final_due
        )
        self._insert_job(
            conn,
            f"evaluate:{iso_date(today)}",
            "EVALUATE",
            today,
            cutoff_at(today),
        )

        yesterday = today - timedelta(days=1)
        has_config = conn.execute(
            "SELECT 1 FROM config_versions WHERE effective_date <= ? LIMIT 1",
            (iso_date(yesterday),),
        ).fetchone()
        if has_config is not None and now >= cutoff_at(yesterday):
            self._insert_job(
                conn,
                f"evaluate:{iso_date(yesterday)}",
                "EVALUATE",
                yesterday,
                cutoff_at(yesterday),
            )

    def _insert_job(self, conn, job_key, kind, local_day, due) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO scheduled_jobs"
            " (job_key, kind, local_date, due_at, state, attempts, updated_at)"
            " VALUES (?, ?, ?, ?, 'PENDING', 0, ?)",
            (
                job_key,
                kind,
                iso_date(local_day),
                utc_iso(due),
                utc_iso(self._now()),
            ),
        )

    def _run_due(self, now) -> list[dict[str, Any]]:
        with self.engine.repo.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM scheduled_jobs WHERE state = 'PENDING' AND due_at <= ?"
                " ORDER BY due_at, job_key",
                (utc_iso(now),),
            ).fetchall()
        ran: list[dict[str, Any]] = []
        for row in rows:
            state, detail = self._run_job(row, now)
            with self.engine.repo.transaction() as conn:
                conn.execute(
                    "UPDATE scheduled_jobs SET state = ?, attempts = attempts + 1,"
                    " updated_at = ? WHERE job_key = ?",
                    (state, utc_iso(now), row["job_key"]),
                )
            ran.append(
                {
                    "job_key": row["job_key"],
                    "kind": row["kind"],
                    "local_date": row["local_date"],
                    "state": state,
                    "detail": detail,
                }
            )
        return ran

    def _run_job(self, row, now) -> tuple[str, str | None]:
        today = local_date_of(now)
        day = datetime.fromisoformat(row["local_date"]).date()
        if row["kind"] == "INGEST":
            try:
                self.engine.ingest()
            except CorosUnavailable as exc:
                return "FAILED", str(exc)
            return "DONE", None
        if row["kind"] == "FINAL_POLL":
            if day != today or now >= cutoff_at(day):
                return "SKIPPED", "obsolete final poll"
            try:
                self.engine.ingest()
            except CorosUnavailable as exc:
                return "FAILED", str(exc)
            return "DONE", None
        if row["kind"] == "REMINDER":
            if day != today or now >= cutoff_at(day):
                return "SKIPPED", "obsolete reminder"
            self.engine.notifier.send(self._reminder_message(day))
            return "DONE", None
        if row["kind"] == "EVALUATE":
            self.engine.advance()
            self.engine.process_pending_effects(now)
            return "DONE", None
        return "SKIPPED", "unknown job kind"

    def _reminder_message(self, day) -> str:
        snapshot = self.engine.check()
        steps = snapshot["steps"]
        message = (
            f"Behaviour OS {iso_date(day)}: steps={steps} target={snapshot['target']} "
            f"deadline={snapshot['cutoff']} stake={snapshot['coverage']['state']}."
        )
        review = self.engine.operator_review_guidance()
        return f"{message} {review}" if review else message
