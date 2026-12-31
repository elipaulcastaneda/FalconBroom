"""Persistent cloud automatic-workflow schedule worker."""

import asyncio
import logging
import os
import signal
from pathlib import Path
from uuid import UUID

from starlette.requests import Request

from . import desktop_vault
from . import main as fb


logger = logging.getLogger("fbroom.workflow_worker")
_SCHEDULE_PATH = "/desktop/reusable-workflows/automatic-schedules/tick"


def _schedule_users() -> list[dict[str, str]]:
    users = {}
    for path in fb._record_files(fb.RECIPES_DIR, "workflowauto_*.json"):
        record = fb._read_record(path)
        if record.get("type") != "reusable_workflow_automatic_schedule":
            continue
        owner = record.get("owner")
        raw_user_id = owner.get("user_id") if isinstance(owner, dict) else None
        try:
            user_id = str(UUID(str(raw_user_id)))
        except (ValueError, TypeError, AttributeError) as error:
            raise RuntimeError(f"Automatic schedule has an invalid owner: {path.name}") from error
        users[user_id] = {"id": user_id}
    return [users[user_id] for user_id in sorted(users)]


def _request_for_user(user: dict[str, str]) -> Request:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": _SCHEDULE_PATH,
        "raw_path": _SCHEDULE_PATH.encode("ascii"),
        "query_string": b"",
        "headers": [
            (b"x-falconbroom-expected-account", user["id"].encode("ascii")),
        ],
        "client": ("127.0.0.1", 0),
        "server": ("localhost", 443),
    }
    request = Request(scope)
    request.state.desktop_verified_user = user
    return request


def run_once() -> tuple[int, int]:
    if os.environ.get("ENV", "").strip().lower() != "production":
        raise RuntimeError("The persistent workflow worker requires ENV=production")
    if fb._is_local_desktop_mode() or not desktop_vault.is_cloud_enabled():
        raise RuntimeError("The persistent workflow worker requires cloud vault mode")
    if not desktop_vault.cloud_migration_complete():
        raise RuntimeError("Cloud data migration has not completed; worker will not process schedules")

    checked = 0
    failed = 0
    for user in _schedule_users():
        try:
            with fb._automatic_tick_guard():
                with desktop_vault.request_workspace():
                    result = fb._run_due_automatic_workflow(_request_for_user(user))
            checked += 1
            if result.get("schedule"):
                logger.info("Processed an automatic schedule check for account %s", user["id"])
        except fb.AutomaticScheduleBusy:
            logger.debug("Schedule check skipped because another process holds the shared lock")
        except Exception:
            failed += 1
            logger.exception("Automatic schedule worker failed for account %s", user["id"])
    return checked, failed


def _poll_seconds() -> int:
    try:
        seconds = int(os.environ.get("FALCONBROOM_SCHEDULE_WORKER_POLL_SECONDS", "15"))
    except ValueError as error:
        raise RuntimeError("FALCONBROOM_SCHEDULE_WORKER_POLL_SECONDS must be an integer") from error
    if not 5 <= seconds <= 3600:
        raise RuntimeError("FALCONBROOM_SCHEDULE_WORKER_POLL_SECONDS must be between 5 and 3600")
    return seconds


async def serve(stop: asyncio.Event) -> None:
    if os.environ.get("ENV", "").strip().lower() != "production":
        raise RuntimeError("The persistent workflow worker requires ENV=production")
    poll_seconds = _poll_seconds()
    waiting_logged = False
    while not stop.is_set():
        if desktop_vault.cloud_migration_complete(Path("data")):
            break
        if not waiting_logged:
            logger.info("Waiting for API startup and cloud data migration to complete")
            waiting_logged = True
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
        except asyncio.TimeoutError:
            pass
    if stop.is_set():
        return

    desktop_vault.initialize_cloud(Path("data"))
    logger.info("Cloud vault is ready; polling automatic workflow schedules")
    while not stop.is_set():
        try:
            checked, failed = await asyncio.to_thread(run_once)
            if checked or failed:
                logger.info("Schedule poll complete: %s account checks, %s failures", checked, failed)
        except Exception:
            logger.exception("Automatic workflow polling cycle failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
        except asyncio.TimeoutError:
            pass


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    stop = asyncio.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
        except NotImplementedError:
            signal.signal(signum, lambda _signum, _frame: loop.call_soon_threadsafe(stop.set))
    try:
        loop.run_until_complete(serve(stop))
    finally:
        loop.close()


if __name__ == "__main__":
    main()
