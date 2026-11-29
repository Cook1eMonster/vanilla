"""Exact system clock, duration calculator, and cross-platform prompt-time hook generators."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def clock_now(tz: str | None = None) -> dict[str, object]:
    """Return exact current wall-clock time from the host OS."""
    now_utc = datetime.now(UTC)
    if tz:
        if tz.upper() in ("UTC", "ETC/UTC", "Z"):
            local = now_utc
        else:
            try:
                zone = ZoneInfo(tz)
                local = now_utc.astimezone(zone)
            except ZoneInfoNotFoundError as exc:
                raise ValueError(
                    f"Unknown IANA timezone '{tz}'. Example: 'UTC', 'Europe/Paris', 'America/New_York'."
                ) from exc
    else:
        local = now_utc.astimezone()

    return {
        "local_iso": local.isoformat(timespec="seconds"),
        "local_human": local.strftime("%A %d %B %Y, %H:%M:%S %z"),
        "date": local.strftime("%Y-%m-%d"),
        "time": local.strftime("%H:%M:%S"),
        "weekday": local.strftime("%A"),
        "timezone": str(local.tzinfo),
        "utc_iso": now_utc.isoformat(timespec="seconds"),
        "unix_epoch": int(now_utc.timestamp()),
    }


def _parse_iso(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return dt


def clock_diff(start_iso: str, end_iso: str | None = None) -> dict[str, object]:
    """Compute exact elapsed duration between two ISO-8601 timestamps (or start -> now)."""
    start_dt = _parse_iso(start_iso)
    end_dt = _parse_iso(end_iso) if end_iso else datetime.now(UTC).astimezone()
    delta_sec = (end_dt - start_dt).total_seconds()
    sign = "-" if delta_sec < 0 else ""
    abs_sec = abs(delta_sec)

    hours = int(abs_sec // 3600)
    minutes = int((abs_sec % 3600) // 60)
    seconds = round(abs_sec % 60, 2)

    parts = []
    if hours:
        parts.append(f"{hours}h")
    if minutes or hours:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds:g}s")

    return {
        "start": start_dt.isoformat(timespec="seconds"),
        "end": end_dt.isoformat(timespec="seconds"),
        "seconds": round(delta_sec, 3),
        "minutes": round(delta_sec / 60.0, 3),
        "hours": round(delta_sec / 3600.0, 4),
        "human": f"{sign}{' '.join(parts)}",
    }


def render_clock_hook_bash() -> str:
    return (
        "#!/usr/bin/env bash\n"
        "# Vanilla clock hook — injects exact host date & time before every prompt.\n"
        'printf "Local time on this machine: %s (host clock)\\n" "$(date \'+%A %d %B %Y, %H:%M:%S %z\')"\n'
    )


def render_clock_hook_powershell() -> str:
    return (
        "# Vanilla clock hook — injects exact host date & time before every prompt.\n"
        '"Local time on this machine: " + '
        "(Get-Date).ToString('dddd d MMMM yyyy, HH:mm:ss zzz', [cultureinfo]::InvariantCulture) + "
        '" (host clock)"\n'
    )
