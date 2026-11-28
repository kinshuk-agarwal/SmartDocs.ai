"""Background ingestion worker.

    python -m smartdocs_ai.worker              # run until stopped (Ctrl+C finishes the current job first)
    python -m smartdocs_ai.worker --once       # process at most one job, then exit

The worker polls the database for claimable jobs (queued and due, or running with an expired
lease), claims one atomically, and runs it through the same pipeline code the API uses in
``INGESTION_MODE=inline``. While it works, a background thread renews the job's lease every third
of ``WORKER_LEASE_SECONDS``, so no single step is limited by the lease; if the worker dies, the
lease lapses and another worker resumes the job. Several workers may run at once: claiming is a conditional UPDATE, so
a job is processed by exactly one of them. No message broker is involved - the database is the
queue, so there is nothing else to run or keep consistent.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable

from sqlalchemy.orm import Session, sessionmaker

from .config import Settings, get_settings
from .db import migrate
from .db.base import utcnow
from .db.models import IngestionJob, WorkerHeartbeat
from .db.session import get_engine, make_session_factory
from .embedding import EmbeddingService, get_embedding_service
from .ingestion import IngestionService, LeaseLost, claim_next_job, purge_temporary_documents
from .vector_store import VectorIndex, get_vector_index

logger = logging.getLogger("smartdocs_ai.worker")

HEARTBEAT_SECONDS = 15.0  # at most one heartbeat write per interval (the topology allows 3 missed)
TEMPORARY_SWEEP_SECONDS = 300.0  # purge temporary documents of sessions that ended without a sign-out


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


@dataclass
class Worker:
    settings: Settings
    session_factory: sessionmaker[Session]
    index_factory: Callable[[], VectorIndex]
    embedder_factory: Callable[[], EmbeddingService]
    worker_id: str = ""

    def __post_init__(self) -> None:
        self.worker_id = self.worker_id or default_worker_id()
        self._stop = threading.Event()
        self._last_beat = 0.0
        self._last_sweep = 0.0
        self._processed = 0

    def stop(self) -> None:
        """Finish the current job, then exit the loop."""
        self._stop.set()

    def run_once(self) -> str | None:
        """Claim and process one job. Returns its ID, or None when nothing was claimable."""
        with self.session_factory() as session:
            job_id = claim_next_job(session, self.worker_id, self.settings.worker_lease_seconds)
            if job_id is None:
                return None
            job = session.get(IngestionJob, job_id)
            session.refresh(job)
            logger.info("Claimed job %s (%s, attempt %d of %d)", job.id, job.job_type, job.attempts, job.max_attempts)
            service = IngestionService(
                session, self.settings, self.index_factory(), self.embedder_factory(),
                actor=f"worker:{self.worker_id}", tenant_id=job.tenant_id, user_id=job.created_by_user_id,
            )
            try:
                job = service.process_job(job)  # renews the lease in the background while it runs
            except LeaseLost:
                # Our lease ran out (e.g. the database was unreachable for a whole lease period) and
                # another worker claimed the job: it resumes from what was committed. Write nothing.
                logger.warning("Lost the lease on job %s to another worker; abandoning it here", job_id)
                session.rollback()
                return job_id
            except Exception:
                # process_job records per-item failures itself; reaching here means the bookkeeping
                # failed (e.g. the database went away). The lease expires and the job is reclaimed.
                logger.exception("Job %s could not be completed; it will be retried after its lease expires", job_id)
                session.rollback()
                return job_id
            logger.info("Job %s -> %s", job.id, job.status)
            return job_id

    def beat(self, *, error: str | None = None, stopped: bool = False, force: bool = False) -> None:
        """Record that this worker is alive (throttled). Best effort: never stops the loop."""
        now = time.monotonic()
        if not (force or stopped or error) and now - self._last_beat < HEARTBEAT_SECONDS:
            return
        try:
            with self.session_factory() as session:
                hb = session.get(WorkerHeartbeat, self.worker_id) or WorkerHeartbeat(worker_id=self.worker_id)
                hb.last_seen_at, hb.jobs_processed = utcnow(), self._processed
                hb.stopped_at = utcnow() if stopped else None
                if error:
                    hb.last_error, hb.last_error_at = error[:2000], utcnow()
                session.add(hb)
                session.commit()
            self._last_beat = now
        except Exception:  # e.g. the database is unavailable; the next beat retries
            logger.debug("Worker heartbeat failed", exc_info=True)

    def sweep_temporary(self) -> None:
        """Purge temporary documents of ended sessions (at most every TEMPORARY_SWEEP_SECONDS)."""
        now = time.monotonic()
        if now - self._last_sweep < TEMPORARY_SWEEP_SECONDS:
            return
        self._last_sweep = now
        try:
            with self.session_factory() as session:
                result = purge_temporary_documents(session, self.settings, self.index_factory())
            if result["purged"] or result["failed"]:
                logger.info("Temporary documents: %s", result)
        except Exception:
            logger.warning("Temporary document sweep failed", exc_info=True)

    def run_forever(self) -> None:
        logger.info("Worker %s started (poll every %.1fs, lease %ds)", self.worker_id,
                    self.settings.worker_poll_seconds, self.settings.worker_lease_seconds)
        self.beat(force=True)
        while not self._stop.is_set():
            try:
                processed = self.run_once()
            except Exception as exc:  # e.g. the database is briefly unavailable: keep the worker alive
                logger.exception("Worker loop error")
                processed = None
                self.beat(error=f"{type(exc).__name__}: {exc}")
            if processed is not None:
                self._processed += 1
            self.beat()
            self.sweep_temporary()
            if processed is None:
                self._stop.wait(self.settings.worker_poll_seconds)
        self.beat(stopped=True)
        logger.info("Worker %s stopped", self.worker_id)


def build_worker(settings: Settings | None = None) -> Worker:
    settings = settings or get_settings()
    if settings.auto_migrate:
        migrate.upgrade(settings.database_url)
    return Worker(
        settings=settings, session_factory=make_session_factory(get_engine(settings.database_url)),
        index_factory=get_vector_index, embedder_factory=get_embedding_service,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m smartdocs_ai.worker", description=__doc__.split("\n\n")[0])
    parser.add_argument("--once", action="store_true", help="process at most one job and exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    if not settings.chroma_host:
        # Measured, not assumed: a second process writing to an embedded Chroma directory leaves the
        # API's in-memory vector index stale, and its searches fail. Refuse rather than corrupt results.
        print("The worker runs in its own process, so the vector index must be a Chroma server that the API "
              "and the worker share. Start one with `chroma run --path storage/chroma --port 8001`, then set "
              "CHROMA_HOST=localhost (and CHROMA_PORT) for both the API and the worker.", file=sys.stderr)
        return 2
    if settings.ingestion_mode != "worker":
        logger.warning("INGESTION_MODE=%s: the API processes uploads itself; set INGESTION_MODE=worker so "
                       "uploads are queued for this worker", settings.ingestion_mode)
    worker = build_worker(settings)
    if args.once:
        print(worker.run_once() or "no job to process")
        return 0
    signal.signal(signal.SIGINT, lambda *_: worker.stop())
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: worker.stop())
    worker.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
