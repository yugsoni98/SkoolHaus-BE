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
mode, then fields that vary by model. Each punch is kept once."""

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ratelimit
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
MAX_LINES = 2000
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


async def _upload(
    request: Request, SN: str, table: str, Stamp: str, key: str | None
) -> PlainTextResponse:
    serial = SN.strip()[:40]
    if not serial:
        return NO
    await ratelimit.hit(f"rl:device:{serial}", 120, 60)
    raw = (await request.body())[: 512 * 1024].decode("utf-8", "replace")
    registry = request.app.state.registry
    async with unit_of_work() as db:
        dev = await _device(db, serial, request, key)
        if dev is None:
            return NO
        dev.last_seen = datetime.now(UTC)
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
            taken = 0
            for line in raw.splitlines()[:MAX_LINES]:
                parsed = _parse(line)
                if parsed is None:
                    continue
                pin, at, state, verify = parsed
                who = users.get(pin)
                new = (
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
                        )
                        .on_conflict_do_nothing()
                        .returning(DevicePunch.id)
                    )
                ).scalar_one_or_none()
                if new is None:
                    continue
                taken += 1
                if who and who.staff_id:
                    staff = await db.get(StaffProfile, who.staff_id)
                    if staff is not None:
                        await staffdays.from_punch(
                            db, staff, at, settings.staff_half_day_hours, at.astimezone(IST).date()
                        )
            if Stamp.isdigit():
                dev.last_stamp = Stamp[:20]
    return PlainTextResponse(f"OK: {taken}")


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
