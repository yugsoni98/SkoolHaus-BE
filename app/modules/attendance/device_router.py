"""Punch machines in push mode (ZKTeco, eSSL and others built on the same protocol).

The machine calls GET /iclock/cdata to say hello and get its options, POSTs punch lines to
/iclock/cdata?table=ATTLOG, and polls /iclock/getrequest for commands. It names itself only
by serial number, and the serial is printed on the machine, so the serial alone is never
enough: a registered, active machine is heard only when it calls with its own key in the path
(/iclock/k/<key>/cdata) or from the address the school pinned for it. A call from a registered
serial that fails both is refused and counted on the machine, so the school sees it on the
devices screen, and the first refusal in an hour goes in the school's audit log. Machines
usually call /iclock/ at the server's root; the web server maps that path here (see
docs/devices.md).

Each punch line is tab-separated: user id, local time (YYYY-MM-DD HH:MM:SS), state, verify
mode, then fields that vary by model. Each punch is kept once. A punch dated far ahead
of the server's clock, or before the machine was added, is kept but flagged and not
counted, since the machine's clock is wrong."""

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ratelimit
from app.core.clock import school_date
from app.core.db.ids import uuid7
from app.core.db.session import unit_of_work
from app.core.db.tenant import TenantContext, apply_tenant, tenant_scope
from app.core.logging import get_logger
from app.modules.attendance import staffdays
from app.modules.attendance.models import AttendanceDevice, DevicePunch, DeviceUser
from app.modules.attendance.settings import AttendanceSettings
from app.modules.audit.writer import audit
from app.modules.people.models import StaffProfile
from app.modules.platform import settings_store

router = APIRouter()
IST = ZoneInfo("Asia/Kolkata")
MAX_LINES = 2000  # new punches stored from one call
MAX_BYTES = 512 * 1024
NO = PlainTextResponse("", status_code=404)
log = get_logger("attendance.devices")


def new_key() -> tuple[str, str]:
    """A fresh machine key and the hash that is kept."""
    key = secrets.token_urlsafe(24)
    return key, hash_key(key)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _allowed(dev: AttendanceDevice, key: str | None, client: str | None) -> bool:
    if key is not None and dev.key_hash and hmac.compare_digest(hash_key(key), dev.key_hash):
        return True
    return bool(dev.allowed_ip) and client == dev.allowed_ip


async def _device(
    db: AsyncSession, serial: str, request: Request, key: str | None = None
) -> AttendanceDevice | None:
    client = request.client.host if request.client else None
    org = (
        await db.execute(text("SELECT org_id FROM device_route WHERE serial = :s"), {"s": serial})
    ).scalar_one_or_none()
    if org is None:
        log.warning("device_unknown", serial=serial, ip=client)
        return None
    await apply_tenant(db, org)
    dev = (
        await db.execute(select(AttendanceDevice).where(AttendanceDevice.serial == serial))
    ).scalar_one_or_none()
    if dev is None or not dev.active:
        return None
    if _allowed(dev, key, client):
        return dev
    now = datetime.now(UTC)
    first_in_hour = dev.refused_at is None or now - dev.refused_at > timedelta(hours=1)
    dev.refused_at, dev.refused_ip = now, (client or "")[:45] or None
    dev.refused_count = (dev.refused_count or 0) + 1
    log.warning("device_refused", serial=serial, ip=client, with_key=key is not None)
    if first_in_hour:
        with tenant_scope(TenantContext(org_id=dev.org_id)):
            await audit(
                db,
                "attendance.device.refused",
                org_id=dev.org_id,
                target_type="attendance_device",
                target_id=dev.id,
                school_id=dev.school_id,
                changes={"ip": dev.refused_ip, "with_key": key is not None},
            )
    return None


def _parse(line: str) -> tuple[str, datetime, str | None, str | None] | None:
    parts = line.rstrip("\r").split("\t")
    if len(parts) < 2 or not parts[0].strip():
        return None
    try:
        local = datetime.strptime(parts[1].strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    except ValueError:
        return None
    state = parts[2].strip()[:4] if len(parts) > 2 else None
    verify = parts[3].strip()[:4] if len(parts) > 3 else None
    return parts[0].strip()[:20], local, state, verify


@router.get("/cdata")
async def hello(request: Request, SN: str = "") -> PlainTextResponse:
    return await _hello(request, SN, None)


@router.get("/k/{key}/cdata")
async def hello_with_key(request: Request, key: str, SN: str = "") -> PlainTextResponse:
    return await _hello(request, SN, key)


async def _hello(request: Request, SN: str, key: str | None) -> PlainTextResponse:
    serial = SN.strip()[:40]
    if not serial:
        return NO
    await ratelimit.hit(f"rl:device:{serial}", 120, 60)
    async with unit_of_work() as db:
        dev = await _device(db, serial, request, key)
        if dev is None:
            return NO
        dev.last_seen = datetime.now(UTC)
        stamp = dev.last_stamp or "0"
    lines = [
        f"GET OPTION FROM: {serial}",
        f"ATTLOGStamp={stamp}",
        "OPERLOGStamp=9999",
        "ATTPHOTOStamp=None",
        "ErrorDelay=30",
        "Delay=10",
        "TransTimes=00:00;14:05",
        "TransInterval=1",
        "TransFlag=TransData AttLog",
        "TimeZone=5.5",
        "Realtime=1",
        "Encrypt=None",
    ]
    return PlainTextResponse("\n".join(lines) + "\n")


@router.post("/cdata")
async def upload(
    request: Request,
    SN: str = "",
    table: str = "",
    Stamp: str = "",
) -> PlainTextResponse:
    return await _upload(request, SN, table, Stamp, None)


@router.post("/k/{key}/cdata")
async def upload_with_key(
    request: Request,
    key: str,
    SN: str = "",
    table: str = "",
    Stamp: str = "",
) -> PlainTextResponse:
    return await _upload(request, SN, table, Stamp, key)


async def _read_body(request: Request) -> tuple[str, bool]:
    """Up to MAX_BYTES of the body, cut at the last whole line. True when more was sent."""
    buf = bytearray()
    more = False
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > MAX_BYTES:
            more = True
            break
    if more:
        buf = buf[:MAX_BYTES]
        cut = buf.rfind(b"\n")
        buf = buf[: cut + 1] if cut >= 0 else bytearray()
    return buf.decode("utf-8", "replace"), more


def clock_flag(
    at: datetime, received: datetime, dev: AttendanceDevice, ahead_minutes: int
) -> str | None:
    """A punch from a machine whose clock is wrong is kept but not counted."""
    if at > received + timedelta(minutes=ahead_minutes):
        return "future"
    if dev.created_at is not None and at < dev.created_at:
        return "before_device"
    return None


async def _upload(
    request: Request, SN: str, table: str, Stamp: str, key: str | None
) -> PlainTextResponse:
    """Stores a batch of punches and answers "OK: n", n being the lines read. A batch past
    MAX_BYTES or MAX_LINES new punches is read only in part: the answer counts only what
    was read and the stamp isn't moved on, so the machine sends the rest again."""
    serial = SN.strip()[:40]
    if not serial:
        return NO
    await ratelimit.hit(f"rl:device:{serial}", 120, 60)
    raw, more = await _read_body(request)
    registry = request.app.state.registry
    async with unit_of_work() as db:
        dev = await _device(db, serial, request, key)
        if dev is None:
            return NO
        received = datetime.now(UTC)
        dev.last_seen = received
        if table != "ATTLOG":
            return PlainTextResponse("OK")
        with tenant_scope(TenantContext(org_id=dev.org_id)):
            settings: AttendanceSettings = await settings_store.read(
                db, registry, dev.org_id, dev.school_id, "attendance"
            )
            users = {
                u.pin: u
                for u in (
                    await db.execute(
                        select(DeviceUser).where(DeviceUser.school_id == dev.school_id)
                    )
                ).scalars()
            }
            lines = [ln for ln in raw.splitlines() if ln.strip()]
            parsed = [_parse(ln) for ln in lines]
            stamps = [p[1] for p in parsed if p is not None]
            seen: set[tuple[str, datetime]] = set()
            if stamps:
                seen = {
                    (pin, at)
                    for pin, at in (
                        await db.execute(
                            select(DevicePunch.pin, DevicePunch.punched_at).where(
                                DevicePunch.device_id == dev.id,
                                DevicePunch.punched_at >= min(stamps),
                                DevicePunch.punched_at <= max(stamps),
                            )
                        )
                    ).all()
                }
            read, new = 0, 0
            days: set[tuple[uuid.UUID, date]] = set()
            for line, got in zip(lines, parsed, strict=True):
                if got is None or (got[0], got[1]) in seen:
                    read += 1  # unreadable or already kept: nothing to store
                    continue
                if new >= MAX_LINES:
                    more = True
                    break
                pin, at, state, verify = got
                seen.add((pin, at))
                who = users.get(pin)
                flag = clock_flag(at, received, dev, settings.punch_future_minutes)
                await db.execute(
                    insert(DevicePunch)
                    .values(
                        id=uuid7(),
                        org_id=dev.org_id,
                        school_id=dev.school_id,
                        device_id=dev.id,
                        pin=pin,
                        punched_at=at,
                        state=state,
                        verify=verify,
                        raw=line[:200],
                        staff_id=who.staff_id if who else None,
                        student_id=who.student_id if who else None,
                        flag=flag,
                    )
                    .on_conflict_do_nothing()
                )
                read += 1
                new += 1
                if who and who.staff_id and flag is None:
                    days.add((who.staff_id, school_date(at)))
            for staff_id, on in sorted(days):
                staff = await db.get(StaffProfile, staff_id)
                if staff is not None:
                    await staffdays.rebuild_day(db, staff, on, settings)
            if Stamp.isdigit() and not more:
                dev.last_stamp = Stamp[:20]
            if more:
                log.info("device_batch_partial", serial=serial, read=read, lines=len(lines))
    return PlainTextResponse(f"OK: {read}")


@router.get("/getrequest")
async def commands(request: Request, SN: str = "") -> PlainTextResponse:
    return await _commands(request, SN, None)


@router.get("/k/{key}/getrequest")
async def commands_with_key(request: Request, key: str, SN: str = "") -> PlainTextResponse:
    return await _commands(request, SN, key)


async def _commands(request: Request, SN: str, key: str | None) -> PlainTextResponse:
    serial = SN.strip()[:40]
    async with unit_of_work() as db:
        dev = await _device(db, serial, request, key) if serial else None
        if dev is None:
            return NO
        dev.last_seen = datetime.now(UTC)
    return PlainTextResponse("OK")


__all__ = ["router", "uuid"]
