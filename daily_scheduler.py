import asyncio
import json
import os
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Dict, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from loguru import logger

from run_all_daily_batches import run_all_and_notify

_batch_lock = asyncio.Lock()
_reschedule_event: Optional[asyncio.Event] = None
SCHEDULER_CONFIG_FILE = os.getenv(
    "SCHEDULER_CONFIG_FILE",
    os.path.join(os.path.dirname(__file__), "scheduler_config.json"),
)

_runtime_config: Dict[str, Optional[object]] = {
    "enabled": None,
    "hour": None,
    "minute": None,
    "timezone": None,
}


def _load_persisted_config() -> None:
    try:
        if os.path.exists(SCHEDULER_CONFIG_FILE):
            with open(SCHEDULER_CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k in ("enabled", "hour", "minute", "timezone"):
                    if k in data and data[k] is not None:
                        _runtime_config[k] = data[k]
    except Exception as e:
        logger.warning(f"Failed to load persisted scheduler config: {e}")


def _save_persisted_config(cfg: Dict) -> None:
    try:
        tmp_path = f"{SCHEDULER_CONFIG_FILE}.tmp"
        payload = {
            "enabled": cfg["enabled"],
            "hour": cfg["hour"],
            "minute": cfg["minute"],
            "timezone": cfg["timezone"],
        }
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, SCHEDULER_CONFIG_FILE)
    except Exception as e:
        logger.warning(f"Failed to save persisted scheduler config: {e}")


_load_persisted_config()

_scheduler_state: Dict[str, Optional[str]] = {
    "last_run_at": None,
    "last_status": None,
    "next_run_at": None,
    "is_running": "false",
}


def get_scheduler_timezone(tz_name: str = "Asia/Kolkata") -> tzinfo:
    """Resolve configured timezone with a safe IST fallback if tzdata is unavailable."""
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        if tz_name == "Asia/Kolkata":
            return timezone(timedelta(hours=5, minutes=30), name="IST")
        return timezone.utc


def seconds_until_next_run(
    hour: int = 6,
    minute: int = 0,
    tz_name: str = "Asia/Kolkata",
    now: Optional[datetime] = None,
) -> Tuple[float, datetime]:
    """Return (seconds_to_wait, next_run_datetime) for the next daily HH:MM trigger."""
    tz = get_scheduler_timezone(tz_name)
    current = now.astimezone(tz) if now is not None else datetime.now(tz)
    target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= current:
        target += timedelta(days=1)
    wait_seconds = max((target - current).total_seconds(), 0.0)
    return wait_seconds, target


def acquire_daily_run_lock(run_date: str, lock_dir: str = ".") -> bool:
    """Atomically claim today's batch lock file so multi-worker servers run once per day."""
    os.makedirs(lock_dir, exist_ok=True)
    lock_path = os.path.join(lock_dir, f".daily_batch_{run_date}.lock")
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, f"pid={os.getpid()} started={datetime.now().isoformat()}\n".encode("utf-8"))
        finally:
            os.close(fd)
        return True
    except FileExistsError:
        return False
    except Exception as e:
        logger.warning(f"Failed to acquire daily run lock {lock_path}: {e}")
        return True


def get_scheduler_config() -> Dict:
    enabled = (
        bool(_runtime_config["enabled"])
        if _runtime_config["enabled"] is not None
        else os.getenv("ENABLE_DAILY_SCHEDULER", "true").lower() == "true"
    )
    hour = (
        int(_runtime_config["hour"])
        if _runtime_config["hour"] is not None
        else int(os.getenv("DAILY_BATCH_HOUR", "6"))
    )
    minute = (
        int(_runtime_config["minute"])
        if _runtime_config["minute"] is not None
        else int(os.getenv("DAILY_BATCH_MINUTE", "0"))
    )
    tz_name = (
        str(_runtime_config["timezone"])
        if _runtime_config["timezone"] is not None
        else os.getenv("DAILY_BATCH_TIMEZONE", "Asia/Kolkata")
    )
    lock_dir = os.getenv("DAILY_BATCH_LOCK_DIR", ".")
    return {
        "enabled": enabled,
        "hour": hour,
        "minute": minute,
        "timezone": tz_name,
        "lock_dir": lock_dir,
    }


def update_scheduler_config(
    enabled: Optional[bool] = None,
    hour: Optional[int] = None,
    minute: Optional[int] = None,
    timezone_name: Optional[str] = None,
) -> Dict:
    """Update auto-scheduler settings at runtime and wake the loop to reschedule."""
    if enabled is not None:
        _runtime_config["enabled"] = bool(enabled)
    if hour is not None:
        if not (0 <= hour <= 23):
            raise ValueError("hour must be between 0 and 23")
        _runtime_config["hour"] = int(hour)
    if minute is not None:
        if not (0 <= minute <= 59):
            raise ValueError("minute must be between 0 and 59")
        _runtime_config["minute"] = int(minute)
    if timezone_name is not None:
        _runtime_config["timezone"] = timezone_name

    cfg = get_scheduler_config()
    _save_persisted_config(cfg)
    if cfg["enabled"]:
        _, next_run = seconds_until_next_run(cfg["hour"], cfg["minute"], cfg["timezone"])
        _scheduler_state["next_run_at"] = next_run.isoformat()
    else:
        _scheduler_state["next_run_at"] = None

    if _reschedule_event is not None:
        _reschedule_event.set()

    return get_scheduler_status()


def get_scheduler_status() -> Dict:
    cfg = get_scheduler_config()
    _, next_run_str = (None, None)
    if cfg["enabled"]:
        _, next_run = seconds_until_next_run(cfg["hour"], cfg["minute"], cfg["timezone"])
        next_run_str = _scheduler_state["next_run_at"] or next_run.isoformat()
    h24 = cfg["hour"]
    ampm = "AM" if h24 < 12 else "PM"
    h12 = 12 if (h24 % 12 == 0) else (h24 % 12)
    return {
        "enabled": cfg["enabled"],
        "scheduled_time": f"{h24:02d}:{cfg['minute']:02d}",
        "scheduled_time_12h": f"{h12:02d}:{cfg['minute']:02d} {ampm}",
        "timezone": cfg["timezone"],
        "is_running": _batch_lock.locked(),
        "next_run_at": next_run_str,
        "last_run_at": _scheduler_state["last_run_at"],
        "last_status": _scheduler_state["last_status"],
    }


async def execute_all_batches(trigger: str = "manual"):
    """Run all active client batches and send the DS summary email, preventing overlapping runs."""
    if _batch_lock.locked():
        logger.warning(f"Skipped {trigger} batch run: a batch is already in progress.")
        return

    cfg = get_scheduler_config()
    async with _batch_lock:
        _scheduler_state["is_running"] = "true"
        _scheduler_state["last_run_at"] = datetime.now(
            get_scheduler_timezone(cfg["timezone"])
        ).isoformat()
        try:
            logger.info(f"Starting {trigger} full daily batch (BlueDart -> L&T -> NPCI + DS report)...")
            await run_all_and_notify()
            _scheduler_state["last_status"] = f"SUCCESS ({trigger})"
            logger.info(f"Completed {trigger} full daily batch.")
        except Exception as e:
            _scheduler_state["last_status"] = f"FAILED ({trigger}): {type(e).__name__}: {e}"
            logger.error(f"{trigger} full daily batch failed: {e}")
        finally:
            _scheduler_state["is_running"] = "false"


async def daily_batch_scheduler_loop():
    """Background loop that triggers run_all_and_notify() daily at the configured time (default 06:00 IST)."""
    global _reschedule_event
    _reschedule_event = asyncio.Event()

    try:
        while True:
            _reschedule_event.clear()
            cfg = get_scheduler_config()

            if not cfg["enabled"]:
                _scheduler_state["next_run_at"] = None
                logger.info("In-app daily batch scheduler is paused/disabled; waiting for re-enable.")
                await _reschedule_event.wait()
                continue

            wait_seconds, next_run = seconds_until_next_run(
                cfg["hour"], cfg["minute"], cfg["timezone"]
            )
            _scheduler_state["next_run_at"] = next_run.isoformat()
            logger.info(
                f"Next scheduled daily batch run at {next_run.isoformat()} (in {wait_seconds:.0f}s)"
            )

            try:
                await asyncio.wait_for(_reschedule_event.wait(), timeout=wait_seconds)
                logger.info("Scheduler configuration updated via API; recalculating next run time.")
                continue
            except asyncio.TimeoutError:
                pass

            run_date = next_run.strftime("%Y-%m-%d")
            if not acquire_daily_run_lock(run_date, cfg["lock_dir"]):
                logger.info(f"Daily batch for {run_date} already claimed by another worker; skipping.")
                await asyncio.sleep(1)
                continue

            await execute_all_batches(trigger=f"scheduled_{cfg['hour']:02d}:{cfg['minute']:02d}")
    except asyncio.CancelledError:
        logger.info("Daily batch scheduler task cancelled on shutdown.")
        raise
