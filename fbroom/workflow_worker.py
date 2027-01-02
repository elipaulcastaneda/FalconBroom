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
            result = _run_schedule_for_account(user)
            if result is None:
                continue
            checked += 1
            if result.get("schedule"):
                logger.info("Processed an automatic schedule check for account %s", user["id"])
        except fb.AutomaticScheduleBusy:
            logger.debug("Schedule check skipped because another process holds the shared lock")
        except TimeoutError:
            logger.info("Skipped automatic schedules while account deletion is fencing writes")
        except Exception:
            failed += 1
            logger.exception("Automatic schedule worker failed for account %s", user["id"])
    return checked, failed


def _run_schedule_for_account(user: dict[str, str]) -> dict | None:
    account_lock = fb.account_deletion_gate.AccountWriteLock(user["id"])
    account_lock.acquire(exclusive=False)
    try:
        if fb.account_deletion_gate.account_is_blocked(user["id"]):
            logger.info("Skipped automatic schedules while account deletion is active")
            return None
        with fb._automatic_tick_guard():
            with desktop_vault.request_workspace():
                return fb._run_due_automatic_workflow(_request_for_user(user))
    finally:
        account_lock.release()


def _complete_pending_local_deletion(job: dict) -> None:
    user_id = job.get("user_id")
    if not isinstance(user_id, str) or not fb._is_uuid(user_id):
        raise RuntimeError("Invalid deletion account in recovery record")
    if job.get("local_status") == "completed":
        return
    if job.get("local_status") != "pending":
        raise RuntimeError("Local deletion requires operator review")
    account_lock = fb.account_deletion_gate.AccountWriteLock(user_id)
    account_lock.acquire(exclusive=True, timeout=10)
    try:
        state = fb.account_deletion_gate.read_account_state(user_id)
        if state is None or state["job_id"] != job["id"] or state["status"] != "pending":
            raise RuntimeError("Local deletion state requires operator review")
        try:
            fb._check_desktop_deletion_ownership()
            fb._check_desktop_deletion_auxiliary_ownership(user_id)
            fb._delete_local_user_data(user_id, job.get("email"))
            (fb._users_dir() / f"{user_id}.json").unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError) as error:
            job["status"] = "local_review_required"
            job["local_status"] = "needs_review"
            fb._save_cloud_deletion_job(job)
            fb.account_deletion_gate.write_account_state(user_id, job["id"], "needs_review")
            raise RuntimeError("Local deletion requires operator review") from error
        job["local_status"] = "completed"
        fb._save_cloud_deletion_job(job)
    finally:
        account_lock.release()


async def _reconcile_deletion_jobs(config: dict) -> None:
    fb._restore_cloud_deletion_tombstones()
    directory = Path("data") / "account_deletions"
    if directory.is_symlink():
        raise RuntimeError("Deletion recovery directory is redirected")
    for encrypted in directory.glob("cloud_deletion_*.json.fbenc"):
        job_id = desktop_vault.logical_path(encrypted).stem
        job = fb._read_cloud_deletion_job(job_id)
        user_id = job.get("user_id")
        if not user_id:
            continue
        if job.get("supabase_job_id"):
            status_code, result = await fb._account_deletion_edge_request(
                config,
                {
                    "action": "status",
                    "job_id": job["supabase_job_id"],
                    "recovery_token": job["recovery_token"],
                },
            )
        else:
            status_code, result = await fb._account_deletion_edge_request(
                config,
                {
                    "action": "find",
                    "user_id": user_id,
                    "recovery_token": job["recovery_token"],
                },
            )
        if status_code == 404:
            continue
        if status_code != 200:
            raise RuntimeError("Deletion job status lookup failed")
        remote_status = result.get("status")
        if remote_status not in {"awaiting_local", "ready", "processing", "needs_review", "completed"}:
            raise RuntimeError("Invalid deletion job status")
        remote_job_id = result.get("job_id")
        if not isinstance(remote_job_id, str) or not fb._is_uuid(remote_job_id):
            raise RuntimeError("Invalid deletion job ID")
        if job.get("supabase_job_id") not in (None, remote_job_id):
            raise RuntimeError("Conflicting Supabase deletion job ID")
        job["supabase_job_id"] = remote_job_id
        if remote_status == "awaiting_local" and job.get("local_status") == "pending":
            await asyncio.to_thread(_complete_pending_local_deletion, job)
        if remote_status == "awaiting_local" and job.get("local_status") == "completed":
            acknowledgement = await fb._account_deletion_worker_request(
                config,
                {
                    "user_id": user_id,
                    "job_id": remote_job_id,
                    "recovery_hash": job["recovery_hash"],
                },
            )
            if acknowledgement.get("status") != "accepted":
                raise RuntimeError("Deletion local-completion acknowledgement failed")
            remote_status = "ready"
        job["status"] = remote_status

        account_status = "pending"
        if remote_status == "needs_review" or job.get("local_status") == "needs_review":
            account_status = "needs_review"
        if remote_status == "completed":
            if job.get("local_status") != "completed":
                job["status"] = "needs_review"
                job["local_status"] = "needs_review"
                account_status = "needs_review"
            else:
                job.update(status="completed", completed_at=fb.datetime.now(fb.timezone.utc).isoformat())
                job.pop("recovery_token", None)
                job.pop("recovery_hash", None)
                job.pop("user_id", None)
                job.pop("email", None)
                account_status = "completed"
        fb._save_cloud_deletion_job(job)
        state = fb.account_deletion_gate.read_account_state(user_id)
        if state is None:
            fb.account_deletion_gate.write_account_state(user_id, job_id, account_status)
        elif state["job_id"] != job_id:
            raise RuntimeError("Conflicting local account deletion state")
        elif state["status"] != account_status:
            fb.account_deletion_gate.write_account_state(user_id, job_id, account_status)


async def poll_deletion_worker_once() -> str:
    if os.environ.get("FALCONBROOM_ACCOUNT_DELETION_ENABLED") != "1":
        return "disabled"
    config = fb._supabase_deletion_config()
    headers = {
        "apikey": config["publishable_key"],
        "Authorization": f"Bearer {config['publishable_key']}",
        "x-falconbroom-worker-secret": os.environ["FALCONBROOM_DELETION_WORKER_SECRET"],
        "Content-Type": "application/json",
    }
    try:
        async with fb.httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            response = await client.post(
                f"{config['project_url']}/functions/v1/delete-account/worker",
                headers=headers,
                json={},
            )
    except fb.httpx.HTTPError as error:
        logger.warning("Deletion worker request failed: %s", type(error).__name__)
        return "unavailable"
    if response.status_code != 200:
        logger.warning("Deletion worker returned HTTP %s", response.status_code)
        return "unavailable"
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError("Invalid deletion worker response")
    status = result.get("status") if isinstance(result, dict) else None
    if status not in {"idle", "completed", "retry", "needs_review"}:
        raise RuntimeError("Invalid deletion worker response")
    await _reconcile_deletion_jobs(config)
    return status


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
    restored = fb._restore_cloud_deletion_tombstones()
    if restored:
        logger.info("Restored %s pending account deletion tombstones", restored)
    logger.info("Cloud vault is ready; polling automatic schedules and enabled deletion jobs")
    while not stop.is_set():
        try:
            checked, failed = await asyncio.to_thread(run_once)
            if checked or failed:
                logger.info("Schedule poll complete: %s account checks, %s failures", checked, failed)
        except Exception:
            logger.exception("Automatic workflow polling cycle failed")
        try:
            removed = await asyncio.to_thread(fb._purge_expired_local_helper_cleanup_requests)
            if removed:
                logger.info("Purged %s expired helper cleanup request(s)", removed)
        except Exception:
            logger.exception("Expired helper cleanup request purge failed")
        try:
            deletion_status = await poll_deletion_worker_once()
            if deletion_status not in {"disabled", "idle"}:
                logger.info("Deletion worker cycle completed with status %s", deletion_status)
        except Exception:
            logger.exception("Account deletion worker cycle failed")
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
