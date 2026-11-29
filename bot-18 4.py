import asyncio
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote
import requests
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputFile,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

try:
    import qrcode
except ImportError:
    qrcode = None


def clean_url(raw: str, default: str = "") -> str:
    val = (raw or "").strip().strip("`\"'[]() ")
    if not val:
        val = default
    if "https://" in val:
        idx = val.find("https://")
        val = val[idx:]
        for sep in ["]", ")", " "]:
            if sep in val:
                val = val.split(sep, 1)[0]
    return val.rstrip("/")


BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
SUPABASE_URL = clean_url(os.environ.get("SUPABASE_URL", ""), "")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
MINI_APP_URL = clean_url(os.environ.get("MINI_APP_URL", ""), "")
if MINI_APP_URL and not MINI_APP_URL.endswith("/"):
    MINI_APP_URL = MINI_APP_URL + "/"
SUB_GATEWAY_URL = clean_url(os.environ.get("SUB_GATEWAY_URL", ""), "")
VPN_GATEWAY_SYNC_URL = clean_url(os.environ.get("VPN_GATEWAY_SYNC_URL", ""), "")
VPN_GATEWAY_API_TOKEN = os.environ.get("VPN_GATEWAY_API_TOKEN", "").strip()
RENDER_KEEPALIVE_URL = clean_url(
    os.environ.get("RENDER_EXTERNAL_URL", "") or os.environ.get("KEEPALIVE_URL", ""),
    "",
)

_admin_raw = os.environ.get("ADMIN_CHAT_ID", "").strip()
ADMIN_CHAT_ID: int | None = int(_admin_raw) if _admin_raw.isdigit() else None

_support_raw = clean_url(os.environ.get("SUPPORT_URL", ""), "")
SUPPORT_URL: str | None = (
    _support_raw
    if _support_raw
    else (f"tg://user?id={ADMIN_CHAT_ID}" if ADMIN_CHAT_ID else None)
)

VLESS_HOST = os.environ.get("VLESS_HOST", "").strip()
VLESS_PORT = os.environ.get("VLESS_PORT", "443").strip()
VLESS_SNI = os.environ.get("VLESS_SNI", "").strip()
VLESS_PBK = os.environ.get("VLESS_PBK", "").strip()
VLESS_SID = os.environ.get("VLESS_SID", "").strip()
VLESS_FP = os.environ.get("VLESS_FP", "chrome").strip()
VLESS_FLOW = os.environ.get("VLESS_FLOW", "xtls-rprx-vision").strip()

TARIFFS = {
    "1m": {"label": "1 месяц", "full_label": "1 месяц — 120 ₽", "days": 30, "devices": 4, "price": 120},
    "3m": {"label": "3 месяца", "full_label": "3 месяца — 299 ₽", "days": 90, "devices": 4, "price": 299},
    "6m": {"label": "6 месяцев", "full_label": "6 месяцев — 539 ₽", "days": 180, "devices": 4, "price": 539},
    "12m": {"label": "12 месяцев", "full_label": "12 месяцев — 999 ₽", "days": 365, "devices": 5, "price": 999},
}

INITIAL_PROMO_CODES = {
    "Maestro7378": {"max_uses": 10, "bonus_days": 1},
    "Maestro5burger": {"max_uses": 10, "bonus_days": 1},
    "Maestro🍔": {"max_uses": 10, "bonus_days": 1},
}


class SupabaseError(Exception):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


class OperationFailedError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def sb_headers():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }


def _classify_http_error(resp: requests.Response) -> SupabaseError:
    status = resp.status_code
    if status in (401, 403):
        return SupabaseError("auth", f"Supabase auth error (HTTP {status})")
    if status == 404:
        return SupabaseError("not_found", f"Supabase endpoint/resource not found (HTTP {status})")
    return SupabaseError("http", f"Supabase HTTP error {status}")


def sb_get(table: str, params: dict):
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise SupabaseError("auth", "Supabase URL or service role key is missing")
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    try:
        r = requests.get(url, headers=sb_headers(), params=params, timeout=15)
    except requests.RequestException as exc:
        raise SupabaseError("connection", f"Supabase GET connection error: {exc}") from exc
    if not r.ok:
        raise _classify_http_error(r)
    try:
        return r.json()
    except ValueError as exc:
        raise SupabaseError("parse", f"Invalid JSON from Supabase GET: {exc}") from exc


def sb_upsert(table: str, payload: dict, on_conflict: str = "user_id"):
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise SupabaseError("auth", "Supabase URL or service role key is missing")
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    params = {"on_conflict": on_conflict} if on_conflict else {}
    try:
        r = requests.post(url, headers=sb_headers(), params=params, json=payload, timeout=15)
    except requests.RequestException as exc:
        raise SupabaseError("connection", f"Supabase POST connection error: {exc}") from exc
    if not r.ok:
        raise _classify_http_error(r)
    try:
        return r.json()
    except ValueError as exc:
        raise SupabaseError("parse", f"Invalid JSON from Supabase POST: {exc}") from exc


def sb_patch(table: str, match_params: dict, payload: dict):
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise SupabaseError("auth", "Supabase URL or service role key is missing")
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    try:
        r = requests.patch(url, headers=sb_headers(), params=match_params, json=payload, timeout=15)
    except requests.RequestException as exc:
        raise SupabaseError("connection", f"Supabase PATCH connection error: {exc}") from exc
    if not r.ok:
        raise _classify_http_error(r)
    try:
        return r.json()
    except ValueError as exc:
        raise SupabaseError("parse", f"Invalid JSON from Supabase PATCH: {exc}") from exc


def sb_rpc(fn_name: str, payload: dict):
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise SupabaseError("auth", "Supabase URL or service role key is missing")
    url = f"{SUPABASE_URL}/rest/v1/rpc/{fn_name}"
    try:
        r = requests.post(url, headers=sb_headers(), json=payload, timeout=15)
    except requests.RequestException as exc:
        raise SupabaseError("connection", f"Supabase RPC {fn_name} connection error: {exc}") from exc
    if not r.ok:
        raise _classify_http_error(r)
    try:
        return r.json()
    except ValueError as exc:
        raise SupabaseError("parse", f"Invalid JSON from Supabase RPC {fn_name}: {exc}") from exc


async def async_sb_get(table: str, params: dict):
    return await asyncio.to_thread(sb_get, table, params)


async def async_sb_upsert(table: str, payload: dict, on_conflict: str = "user_id"):
    return await asyncio.to_thread(sb_upsert, table, payload, on_conflict)


async def async_sb_patch(table: str, match_params: dict, payload: dict):
    return await asyncio.to_thread(sb_patch, table, match_params, payload)


async def async_sb_rpc(fn_name: str, payload: dict):
    return await asyncio.to_thread(sb_rpc, fn_name, payload)


def sync_vpn_gateway_client(
    user_id: int,
    new_uuid: str,
    devices_limit: int,
    expires_at: str | None,
    old_uuid: str | None = None,
    action: str = "upsert",
) -> tuple[bool, str]:
    """
    Синхронизирует состояние клиента с внешним VPN-gateway/панелью, если настроен VPN_GATEWAY_SYNC_URL.
    Если URL не задан, не делает вид, что синхронизация на узел выполнена.
    """
    if not VPN_GATEWAY_SYNC_URL:
        return False, "not_configured"

    headers = {"Content-Type": "application/json"}
    if VPN_GATEWAY_API_TOKEN:
        headers["Authorization"] = f"Bearer {VPN_GATEWAY_API_TOKEN}"

    body = {
        "action": action,
        "user_id": int(user_id),
        "client_uuid": new_uuid,
        "old_client_uuid": old_uuid,
        "devices_limit": int(devices_limit),
        "expires_at": expires_at,
        "vless_host": VLESS_HOST,
        "vless_port": VLESS_PORT,
    }
    try:
        resp = requests.post(
            f"{VPN_GATEWAY_SYNC_URL}/sync/client",
            headers=headers,
            json=body,
            timeout=10,
        )
        if resp.ok:
            return True, "synced"
        return False, f"http_{resp.status_code}"
    except requests.RequestException as exc:
        return False, f"error:{exc}"


async def async_sync_vpn_gateway_client(
    user_id: int,
    new_uuid: str,
    devices_limit: int,
    expires_at: str | None,
    old_uuid: str | None = None,
    action: str = "upsert",
) -> tuple[bool, str]:
    return await asyncio.to_thread(
        sync_vpn_gateway_client,
        user_id,
        new_uuid,
        devices_limit,
        expires_at,
        old_uuid,
        action,
    )


def build_payment_instruction_text(tariff: dict) -> str:
    return (
        "Чтобы оплатить тариф, осуществите перевод по реквизитам из инструкции и укажите ваш Telegram ID в комментарии.\n"
        "Прикрепите скриншот или .PDF в поддержку, выдача моментальная."
    )


def parse_sub_args(tokens: list[str], default_devices: int = 4) -> tuple[timedelta, int]:
    delta = timedelta()
    devices = default_devices
    joined = " ".join(tokens).strip().lower()

    for m in re.finditer(r"(\d+)\s*(d|д|дн|дня|дней)", joined):
        delta += timedelta(days=int(m.group(1)))
    for m in re.finditer(r"(\d+)\s*(h|ч|час|часа|часов)", joined):
        delta += timedelta(hours=int(m.group(1)))
    for m in re.finditer(r"(\d+)\s*(m|м|мин|минута|минуты|минут)", joined):
        delta += timedelta(minutes=int(m.group(1)))

    dev_tagged = re.search(r"(?:dev|u|у|устр)\s*(\d+)|(\d+)\s*(?:dev|u|у|устр)", joined)
    if dev_tagged:
        val = int(dev_tagged.group(1) or dev_tagged.group(2))
        if val > 0:
            devices = val

    plain_nums = [int(t) for t in tokens if t.isdigit()]
    if plain_nums:
        if delta.total_seconds() == 0:
            delta += timedelta(days=plain_nums[0])
            if not dev_tagged and len(plain_nums) >= 2 and plain_nums[1] > 0:
                devices = plain_nums[1]
        elif not dev_tagged:
            if plain_nums[0] > 0:
                devices = plain_nums[0]

    return delta, devices


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def format_remaining(exp_raw: str | None) -> str:
    exp_dt = _parse_iso_utc(exp_raw)
    if not exp_dt:
        return ""
    now = datetime.now(timezone.utc)
    diff = exp_dt - now
    if diff.total_seconds() <= 0:
        return ""
    days = diff.days
    hours = diff.seconds // 3600
    minutes = (diff.seconds % 3600) // 60
    msk_dt = exp_dt.astimezone(timezone(timedelta(hours=3)))
    return f"{msk_dt.strftime('%d.%m.%Y %H:%M')} МСК (осталось {days}д {hours}ч {minutes}м)"


def fetch_user_sub_state(user_id: int) -> dict:
    try:
        rows = sb_get("vpn_subscriptions", {"user_id": f"eq.{user_id}", "limit": "1"})
    except SupabaseError as exc:
        print(f"[DB] fetch_user_sub_state failed ({exc.category}) for uid={user_id}: {exc}")
        return {
            "state": "error",
            "row": None,
            "error_category": exc.category,
            "error_message": str(exc),
        }
    except Exception as exc:
        print(f"[DB] fetch_user_sub_state unexpected error for uid={user_id}: {exc}")
        return {
            "state": "error",
            "row": None,
            "error_category": "parse",
            "error_message": str(exc),
        }

    if not isinstance(rows, list):
        return {
            "state": "error",
            "row": None,
            "error_category": "parse",
            "error_message": "Expected list from vpn_subscriptions",
        }

    if not rows:
        return {
            "state": "missing",
            "row": None,
            "error_category": None,
            "error_message": None,
        }

    row = dict(rows[0])
    is_active = bool(row.get("is_active"))
    exp_dt = _parse_iso_utc(row.get("expires_at"))
    now = datetime.now(timezone.utc)

    if not exp_dt:
        row["is_active"] = False
        return {
            "state": "invalid" if is_active else "expired",
            "row": row,
            "error_category": None,
            "error_message": "Missing or invalid expires_at",
        }

    if not is_active or exp_dt <= now:
        row["is_active"] = False
        return {
            "state": "expired",
            "row": row,
            "error_category": None,
            "error_message": None,
        }

    row["is_active"] = True
    return {
        "state": "active",
        "row": row,
        "error_category": None,
        "error_message": None,
    }


async def async_fetch_user_sub_state(user_id: int) -> dict:
    return await asyncio.to_thread(fetch_user_sub_state, user_id)


def get_user_sub(user_id: int) -> tuple[str, dict | None]:
    info = fetch_user_sub_state(user_id)
    return info["state"], info.get("row")


def ensure_sub_credentials(sub_row: dict, rotate_uuid: bool = False) -> tuple[str, str]:
    if not isinstance(sub_row, dict) or sub_row.get("user_id") is None:
        raise OperationFailedError("invalid_row", "Subscription row missing user_id")

    uid = int(sub_row["user_id"])
    client_uuid = (sub_row.get("client_uuid") or "").strip()
    sub_token = (sub_row.get("sub_token") or "").strip()
    needs_update = False

    if not client_uuid or rotate_uuid:
        client_uuid = str(uuid.uuid4())
        needs_update = True
    if not sub_token or rotate_uuid:
        sub_token = secrets.token_urlsafe(24)
        needs_update = True

    if needs_update:
        patched = sb_patch(
            "vpn_subscriptions",
            {"user_id": f"eq.{uid}"},
            {"client_uuid": client_uuid, "sub_token": sub_token},
        )
        if not isinstance(patched, list) or not patched:
            raise OperationFailedError("persist_failed", "Failed to persist credentials")
        saved_row = patched[0]
        saved_uuid = (saved_row.get("client_uuid") or "").strip()
        saved_token = (saved_row.get("sub_token") or "").strip()
        if saved_uuid != client_uuid or saved_token != sub_token:
            raise OperationFailedError("verify_failed", "Persisted credentials mismatch")
        sub_row["client_uuid"] = saved_uuid
        sub_row["sub_token"] = saved_token
        return saved_uuid, saved_token

    return client_uuid, sub_token


async def async_ensure_sub_credentials(sub_row: dict, rotate_uuid: bool = False) -> tuple[str, str]:
    return await asyncio.to_thread(ensure_sub_credentials, sub_row, rotate_uuid)


def grant_or_extend_sub(
    user_id: int,
    delta: timedelta,
    devices_limit: int = 4,
    rotate_uuid: bool = False,
):
    """
    Атомарно выдаёт или продлевает подписку через PostgreSQL RPC `grant_or_extend_sub_atomic`
    (с блокировкой строки FOR UPDATE), сохраняя fallback на прямой REST-запрос только при отсутствии RPC.
    """
    if int(devices_limit) <= 0:
        raise OperationFailedError("invalid_devices", "devices_limit must be positive")

    add_seconds = int(delta.total_seconds())
    if rotate_uuid and add_seconds == 0:
        state_info = fetch_user_sub_state(user_id)
        if state_info["state"] == "error":
            raise SupabaseError(
                state_info.get("error_category") or "connection",
                state_info.get("error_message") or "Failed to read subscription",
            )
        if state_info["state"] != "active" or not state_info.get("row"):
            raise OperationFailedError("expired_or_missing", "Cannot rotate key without active subscription")
    elif add_seconds <= 0:
        raise OperationFailedError("invalid_delta", "Subscription delta must be positive")

    new_uuid = str(uuid.uuid4())
    new_token = secrets.token_urlsafe(24)

    try:
        rpc_out = sb_rpc(
            "grant_or_extend_sub_atomic",
            {
                "p_user_id": int(user_id),
                "p_add_seconds": add_seconds,
                "p_devices_limit": int(devices_limit),
                "p_rotate_uuid": bool(rotate_uuid),
                "p_new_uuid": new_uuid,
                "p_new_token": new_token,
            },
        )
        if isinstance(rpc_out, list) and rpc_out:
            rpc_out = rpc_out[0]
        if isinstance(rpc_out, dict):
            if rpc_out.get("ok") and isinstance(rpc_out.get("row"), dict):
                return rpc_out["row"]
            raise OperationFailedError(
                str(rpc_out.get("code") or "rpc_rejected"),
                str(rpc_out.get("message") or "RPC grant_or_extend_sub_atomic failed"),
            )
        raise OperationFailedError("rpc_invalid", "Invalid RPC response from grant_or_extend_sub_atomic")
    except SupabaseError as exc:
        if exc.category != "not_found":
            raise
        print("[GRANT] RPC grant_or_extend_sub_atomic not found (404), using fallback read/write")

    now = datetime.now(timezone.utc)
    state_info = fetch_user_sub_state(user_id)
    if state_info["state"] == "error":
        raise SupabaseError(
            state_info.get("error_category") or "connection",
            state_info.get("error_message") or "Failed to read current subscription",
        )

    current = state_info.get("row")
    client_uuid = (current or {}).get("client_uuid")
    sub_token = (current or {}).get("sub_token")

    if not client_uuid or rotate_uuid:
        client_uuid = new_uuid
    if not sub_token or rotate_uuid:
        sub_token = new_token

    existing_dt = _parse_iso_utc((current or {}).get("expires_at"))
    if delta.total_seconds() == 0 and rotate_uuid:
        if not existing_dt or existing_dt <= now:
            raise OperationFailedError("expired_or_missing", "Cannot rotate key without valid active expiry")
        new_exp = existing_dt.isoformat()
    else:
        base_dt = now
        if existing_dt and existing_dt > now:
            base_dt = existing_dt
        new_exp = (base_dt + delta).isoformat()

    fields = {
        "is_active": True,
        "expires_at": new_exp,
        "devices_limit": int(devices_limit),
        "client_uuid": client_uuid,
        "sub_token": sub_token,
    }

    if current:
        patched = sb_patch("vpn_subscriptions", {"user_id": f"eq.{user_id}"}, fields)
        if not isinstance(patched, list) or not patched:
            raise OperationFailedError("update_failed", "Supabase PATCH returned empty result")
        return patched[0]

    payload = {"user_id": user_id, **fields}
    created = sb_upsert("vpn_subscriptions", payload, on_conflict="user_id")
    if not isinstance(created, list) or not created:
        raise OperationFailedError("insert_failed", "Supabase UPSERT returned empty result")
    return created[0]


async def async_grant_or_extend_sub(
    user_id: int,
    delta: timedelta,
    devices_limit: int = 4,
    rotate_uuid: bool = False,
):
    return await asyncio.to_thread(
        grant_or_extend_sub, user_id, delta, devices_limit, rotate_uuid
    )


def get_personal_sub_url(sub_row: dict) -> str:
    if not SUB_GATEWAY_URL:
        return ""
    token = ((sub_row or {}).get("sub_token") or "").strip()
    if token:
        return f"{SUB_GATEWAY_URL}/sub/{token}"
    return ""


def redeem_promo_code(user_id: int, raw_code: str):
    code_key = (raw_code or "").strip()
    if not code_key:
        return False, "Введите промокод."

    sub_state = fetch_user_sub_state(user_id)
    if sub_state["state"] == "error":
        return False, "Ошибка базы данных при проверке подписки. Попробуйте позже."
    if sub_state["state"] != "active" or not sub_state.get("row"):
        return False, "Доступно только с активной подпиской и корректным сроком действия."

    try:
        rpc_res = sb_rpc("redeem_promo_atomic", {"p_user_id": int(user_id), "p_code": code_key})
        if isinstance(rpc_res, list) and rpc_res:
            rpc_res = rpc_res[0]
        if isinstance(rpc_res, dict):
            ok = bool(rpc_res.get("ok"))
            msg = str(rpc_res.get("message") or ("Промокод активирован." if ok else "Не удалось активировать промокод."))
            return ok, msg
        raise OperationFailedError("rpc_format", "Unexpected RPC response from redeem_promo_atomic")
    except SupabaseError as exc:
        print(f"[DB] redeem_promo_code RPC error ({exc.category}): {exc}")
        return False, "Ошибка базы данных при активации промокода. Попробуйте позже."
    except OperationFailedError as exc:
        print(f"[PROMO] {exc.code}: {exc}")
        return False, "Некорректный ответ функции промокодов в базе данных."
    except Exception as exc:
        print(f"[PROMO] unexpected error: {exc}")
        return False, "Временная ошибка при активации промокода."


async def async_redeem_promo_code(user_id: int, raw_code: str):
    return await asyncio.to_thread(redeem_promo_code, user_id, raw_code)


def create_payment_record(user_id: int, username: str | None, tariff_key: str, tariff: dict) -> str:
    if ADMIN_CHAT_ID is None:
        raise OperationFailedError("admin_unconfigured", "ADMIN_CHAT_ID is not configured")
    payment_id = f"pay_{uuid.uuid4().hex[:16]}"
    amount = int(tariff["price"])
    days = int(tariff["days"])
    devices = int(tariff["devices"])
    payload = {
        "payment_id": payment_id,
        "user_id": int(user_id),
        "telegram_id": int(user_id),
        "username": username or "",
        "tariff_key": tariff_key,
        "plan_name": tariff_key,
        "amount_rub": amount,
        "amount": amount,
        "days": days,
        "devices_limit": devices,
        "status": "pending",
    }
    saved = sb_upsert("payments", payload, on_conflict="payment_id")
    if not isinstance(saved, list) or not saved:
        raise OperationFailedError("payment_not_saved", "Payment record was not returned by Supabase")
    row = saved[0]
    if str(row.get("payment_id")) != payment_id or str(row.get("status")) != "pending":
        raise OperationFailedError("payment_mismatch", "Saved payment fields mismatch")
    return payment_id


def parse_approve_callback_data(data: str) -> tuple[int, str, str]:
    parts = data.split("_", 3)
    if len(parts) != 4 or parts[0] != "approve":
        raise OperationFailedError("bad_callback", "Malformed approve callback_data")
    uid_str, tariff_key, payment_id = parts[1], parts[2], parts[3]
    if not uid_str.isdigit():
        raise OperationFailedError("bad_user_id", "Invalid user_id in callback_data")
    if tariff_key not in TARIFFS:
        raise OperationFailedError("unknown_tariff", "Unknown tariff_key in callback_data")
    if not payment_id or not re.fullmatch(r"pay_[0-9a-fA-F]{8,64}", payment_id):
        raise OperationFailedError("bad_payment_id", "Invalid payment_id in callback_data")
    return int(uid_str), tariff_key, payment_id


def approve_payment_idempotent(
    payment_id: str,
    target_uid: int,
    tariff_key: str,
    admin_uid: int | None = None,
) -> tuple[str, dict, dict | None]:
    if ADMIN_CHAT_ID is None:
        raise OperationFailedError("admin_unconfigured", "ADMIN_CHAT_ID is not configured")
    if admin_uid is not None and int(admin_uid) != ADMIN_CHAT_ID:
        raise OperationFailedError("forbidden", "Only ADMIN_CHAT_ID can approve payments")

    tariff = TARIFFS.get(tariff_key)
    if not tariff:
        raise OperationFailedError("unknown_tariff", f"Unknown tariff {tariff_key}")

    rows = sb_get("payments", {"payment_id": f"eq.{payment_id}", "limit": "1"})
    if not isinstance(rows, list) or not rows:
        raise OperationFailedError("payment_not_found", f"Payment {payment_id} not found")

    payment = rows[0]
    if int(payment.get("user_id", -1)) != int(target_uid):
        raise OperationFailedError("user_mismatch", "Payment user_id does not match callback user_id")
    if str(payment.get("tariff_key")) != str(tariff_key):
        raise OperationFailedError("tariff_mismatch", "Payment tariff_key does not match callback tariff_key")
    if int(payment.get("amount_rub", -1)) != int(tariff["price"]):
        raise OperationFailedError("amount_mismatch", "Payment amount_rub does not match tariff price")

    status = str(payment.get("status") or "")
    if status == "approved":
        return "already_approved", tariff, None
    if status != "pending":
        raise OperationFailedError("invalid_status", f"Payment status is '{status}', expected 'pending'")

    new_uuid = str(uuid.uuid4())
    new_token = secrets.token_urlsafe(24)

    rpc_out = sb_rpc(
        "approve_payment_atomic",
        {
            "p_payment_id": payment_id,
            "p_user_id": int(target_uid),
            "p_tariff_key": tariff_key,
            "p_amount_rub": int(tariff["price"]),
            "p_days": int(tariff["days"]),
            "p_devices_limit": int(tariff["devices"]),
            "p_client_uuid": new_uuid,
            "p_sub_token": new_token,
        },
    )
    if isinstance(rpc_out, list) and rpc_out:
        rpc_out = rpc_out[0]
    if not isinstance(rpc_out, dict):
        raise OperationFailedError("rpc_invalid", "Invalid RPC response from approve_payment_atomic")

    outcome = str(rpc_out.get("outcome") or "")
    if outcome == "approved":
        sub_info = fetch_user_sub_state(int(target_uid))
        return "approved", tariff, sub_info.get("row")
    if outcome == "already_approved":
        return "already_approved", tariff, None

    raise OperationFailedError("rpc_rejected", str(rpc_out.get("message") or f"RPC outcome: {outcome}"))


async def send_admin_payment_notification(
    bot,
    payment_id: str,
    target_uid: int,
    username: str | None,
    tariff_key: str,
    tariff: dict,
) -> tuple[bool, str | None]:
    if ADMIN_CHAT_ID is None:
        return False, "ADMIN_CHAT_ID is not configured"
    admin_kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Подтвердить",
                    callback_data=f"approve_{target_uid}_{tariff_key}_{payment_id}",
                )
            ]
        ]
    )
    try:
        await bot.send_message(
            chat_id=ADMIN_CHAT_ID,
            text=(
                f"Заявка от @{username or target_uid} (ID: <code>{target_uid}</code>)\n"
                f"Тариф: <b>{tariff['full_label']}</b>\n"
                f"Сумма: <b>{tariff['price']} ₽</b>\n"
                f"ID заявки: <code>{payment_id}</code>"
            ),
            parse_mode="HTML",
            reply_markup=admin_kb,
        )
        return True, None
    except Exception as exc:
        return False, str(exc)


def generate_qr_png_bytes(data: str) -> bytes | None:
    if not data or qrcode is None:
        return None
    try:
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=4,
        )
        qr.add_data(data)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception as exc:
        print(f"[QR] local generation failed: {exc}")
        return None


def build_happ_deeplink(sub_url: str) -> str:
    return f"happ://add/{quote(sub_url, safe='')}"


def get_support_url() -> str | None:
    env_support = clean_url(os.environ.get("SUPPORT_URL", ""), "")
    if env_support:
        return env_support
    if ADMIN_CHAT_ID:
        return f"tg://user?id={ADMIN_CHAT_ID}"
    return None


def main_keyboard():
    rows = []
    if MINI_APP_URL:
        rows.append([InlineKeyboardButton("📱 Открыть приложение", web_app=WebAppInfo(url=MINI_APP_URL))])
    rows.append([
        InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs"),
        InlineKeyboardButton("⚙️ Управление подпиской", callback_data="menu_manage_sub"),
    ])
    rows.append([
        InlineKeyboardButton("🎁 Промокод", callback_data="menu_promo"),
        InlineKeyboardButton("🌐 Серверы", callback_data="menu_servers"),
    ])
    support_link = get_support_url()
    if support_link:
        rows.append([InlineKeyboardButton("🆘 Поддержка", url=support_link)])
    return InlineKeyboardMarkup(rows)


def manage_sub_keyboard():
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📲 Добавить устройство / QR", callback_data="menu_add_device"),
                InlineKeyboardButton("🔄 Перевыпустить код", callback_data="rotate_key"),
            ],
            [InlineKeyboardButton("⬅️ Назад", callback_data="back_main")],
        ]
    )


def build_start_text(user_id: int, sub_state: dict) -> str:
    state = sub_state.get("state")
    sub = sub_state.get("row")
    if state == "active" and sub:
        rem = format_remaining(sub.get("expires_at"))
        status_line = (
            f"📊 Статус: ✅ Активна до {rem} "
            f"| Устройств: {sub.get('devices_limit', 4)}"
        )
    elif state == "expired":
        status_line = "📊 Статус: ⏳ Подписка истекла"
    elif state == "invalid":
        status_line = "📊 Статус: ⚠️ Некорректный срок подписки"
    elif state == "error":
        status_line = "📊 Статус: ⚠️ Временная ошибка проверки подписки"
    else:
        status_line = "📊 Статус: ❌ Неактивна"

    return (
        "⚡ <b>Maestro VPN</b>\n\n"
        "🚀 Быстрый доступ по подписке и удобный Mini App\n"
        "🎁 Бонусные дни по промокодам — только при активной подписке\n"
        "🆘 Поддержка 24/7 и управление ключами в одном меню\n\n"
        f"🆔 Ваш Telegram ID: <code>{user_id}</code>\n"
        f"{status_line}"
    )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    sub_state = await async_fetch_user_sub_state(user.id)
    text = build_start_text(user.id, sub_state)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=main_keyboard())


async def sub_grant_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sender = update.effective_user
    if ADMIN_CHAT_ID is None:
        await update.message.reply_text(
            "Команда /sub отключена: не задан ADMIN_CHAT_ID.",
            parse_mode="HTML",
        )
        return
    if sender.id != ADMIN_CHAT_ID:
        await update.message.reply_text(
            f"Команда /sub доступна только администратору. Ваш ID: <code>{sender.id}</code>",
            parse_mode="HTML",
        )
        return

    args = context.args or []
    if len(args) < 2 or not args[0].isdigit():
        await update.message.reply_text(
            "Формат: <code>/sub ID 1d 1h 1m</code> (любой порядок, можно указать только часть или число дней/устройств)",
            parse_mode="HTML",
        )
        return

    target_uid = int(args[0])
    current_state = await async_fetch_user_sub_state(target_uid)
    if current_state["state"] == "error":
        await update.message.reply_text(
            "Ошибка чтения подписки из базы данных. Попробуйте позже.",
            parse_mode="HTML",
        )
        return

    current = current_state.get("row")
    current_devices = int((current or {}).get("devices_limit", 4))
    delta, devices = parse_sub_args(args[1:], default_devices=current_devices)

    if delta.total_seconds() <= 0:
        await update.message.reply_text(
            "Укажите время больше нуля, например: <code>/sub 5922226163 1d 1h 1m</code> или <code>/sub 5922226163 7 4</code>",
            parse_mode="HTML",
        )
        return

    try:
        row = await async_grant_or_extend_sub(target_uid, delta=delta, devices_limit=devices)
    except Exception as exc:
        print(f"[GRANT] /sub failed for uid={target_uid}: {exc}")
        await update.message.reply_text(
            "Ошибка при сохранении подписки в базе данных.",
            parse_mode="HTML",
        )
        return

    if isinstance(row, dict):
        await async_sync_vpn_gateway_client(
            user_id=target_uid,
            new_uuid=str(row.get("client_uuid") or ""),
            devices_limit=int(row.get("devices_limit") or devices),
            expires_at=row.get("expires_at"),
            action="upsert",
        )

    exp_str = format_remaining(row.get("expires_at") if isinstance(row, dict) else None)

    await update.message.reply_text(
        f"✅ Подписка выдана пользователю <code>{target_uid}</code>\n"
        f"Срок: <b>{exp_str or 'активна'}</b>\n"
        f"Устройств: <b>{devices}</b>",
        parse_mode="HTML",
    )
    try:
        await context.bot.send_message(
            chat_id=target_uid,
            text=(
                f"✅ Подписка активирована!\n"
                f"Действует до: <b>{exp_str or 'активна'}</b>\n"
                f"Устройств: <b>{devices}</b>"
            ),
            parse_mode="HTML",
            reply_markup=main_keyboard(),
        )
    except Exception:
        pass


async def retry_notify_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Повторная отправка уведомления администратору по pending payment_id (только для администратора)."""
    sender = update.effective_user
    if ADMIN_CHAT_ID is None or sender.id != ADMIN_CHAT_ID:
        await update.message.reply_text("Команда доступна только администратору.")
        return

    args = context.args or []
    if not args or not re.fullmatch(r"pay_[0-9a-fA-F]{8,64}", args[0]):
        await update.message.reply_text("Формат: <code>/retry_pay pay_...</code>", parse_mode="HTML")
        return

    payment_id = args[0]
    try:
        rows = await async_sb_get("payments", {"payment_id": f"eq.{payment_id}", "limit": "1"})
    except Exception as exc:
        await update.message.reply_text(f"⚠️ Ошибка чтения заявки: {exc}")
        return

    if not isinstance(rows, list) or not rows:
        await update.message.reply_text(f"❌ Заявка <code>{payment_id}</code> не найдена.", parse_mode="HTML")
        return

    pay = rows[0]
    if str(pay.get("status")) != "pending":
        await update.message.reply_text(
            f"ℹ️ Заявка <code>{payment_id}</code> имеет статус <b>{pay.get('status')}</b>.",
            parse_mode="HTML",
        )
        return

    t_key = str(pay.get("tariff_key") or "")
    tariff = TARIFFS.get(t_key) or {
        "full_label": f"{t_key} ({pay.get('days', '?')}д)",
        "price": pay.get("amount_rub", "?"),
    }
    ok, err = await send_admin_payment_notification(
        context.bot,
        payment_id=payment_id,
        target_uid=int(pay.get("user_id")),
        username=pay.get("username"),
        tariff_key=t_key,
        tariff=tariff,
    )
    if ok:
        await update.message.reply_text(f"✅ Уведомление по заявке <code>{payment_id}</code> отправлено.", parse_mode="HTML")
    else:
        await update.message.reply_text(f"⚠️ Не удалось отправить уведомление: {err}")


async def minigame_removed_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Команда /minigame отключена.",
        reply_markup=main_keyboard(),
    )


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    await query.answer()
    data = query.data or ""
    user = query.from_user
    support_link = get_support_url()

    if data == "menu_tariffs":
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("1 мес — 120 ₽ (4 устр.)", callback_data="buy_1m")],
                [InlineKeyboardButton("3 мес — 299 ₽ (4 устр.)", callback_data="buy_3m")],
                [InlineKeyboardButton("6 мес — 539 ₽ (4 устр.)", callback_data="buy_6m")],
                [InlineKeyboardButton("12 мес — 999 ₽ (5 устр.)", callback_data="buy_12m")],
                [InlineKeyboardButton("⬅️ Назад", callback_data="back_main")],
            ]
        )
        await query.edit_message_text(
            "💳 <b>Тарифы Maestro VPN</b>\n\n"
            "• 1 месяц — <b>120 ₽</b> (до 4 устройств)\n"
            "• 3 месяца — <b>299 ₽</b> (до 4 устройств)\n"
            "• 6 месяцев — <b>539 ₽</b> (до 4 устройств)\n"
            "• 12 месяцев — <b>999 ₽</b> (до 5 устройств)",
            parse_mode="HTML",
            reply_markup=kb,
        )

    elif data.startswith("buy_"):
        key = data.replace("buy_", "", 1)
        tariff = TARIFFS.get(key)
        if not tariff:
            return
        kb_rows = []
        if support_link:
            kb_rows.append([InlineKeyboardButton("🆘 Поддержка", url=support_link)])
        kb_rows.append([InlineKeyboardButton("✅ Я оплатил", callback_data=f"paid_{key}")])
        kb_rows.append([InlineKeyboardButton("⬅️ Назад к тарифам", callback_data="menu_tariffs")])
        await query.edit_message_text(
            build_payment_instruction_text(tariff),
            reply_markup=InlineKeyboardMarkup(kb_rows),
        )

    elif data.startswith("paid_"):
        key = data.replace("paid_", "", 1)
        tariff = TARIFFS.get(key)
        if not tariff:
            await query.edit_message_text("❌ Неизвестный тариф.", reply_markup=main_keyboard())
            return

        if ADMIN_CHAT_ID is None:
            print("[PAYMENT] paid_ blocked: ADMIN_CHAT_ID is not set")
            await query.edit_message_text(
                "⚠️ Оплата временно недоступна (не настроен получатель заявок).",
                reply_markup=main_keyboard(),
            )
            return

        try:
            payment_id = await asyncio.to_thread(
                create_payment_record, user.id, user.username, key, tariff
            )
        except Exception as exc:
            print(f"[PAYMENT] create_payment_record failed for uid={user.id}: {exc}")
            await query.edit_message_text(
                "⚠️ Не удалось создать заявку на оплату из-за ошибки базы данных. Попробуйте позже.",
                reply_markup=main_keyboard(),
            )
            return

        sent_ok, send_err = await send_admin_payment_notification(
            context.bot,
            payment_id=payment_id,
            target_uid=user.id,
            username=user.username,
            tariff_key=key,
            tariff=tariff,
        )
        if not sent_ok:
            print(f"[PAYMENT] failed to notify admin for payment_id={payment_id}: {send_err}")
            retry_kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔁 Повторить отправку", callback_data=f"retry_pay_{payment_id}")],
                    [InlineKeyboardButton("⬅️ В главное меню", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(
                f"⚠️ Заявка <code>{payment_id}</code> сохранена со статусом <b>pending</b>, "
                f"но не удалось отправить уведомление администратору.\n"
                f"Нажмите «Повторить отправку» или передайте ID заявки в поддержку.",
                parse_mode="HTML",
                reply_markup=retry_kb,
            )
            return

        await query.edit_message_text(
            f"⏳ Заявка <code>{payment_id}</code> создана и отправлена на проверку.",
            parse_mode="HTML",
            reply_markup=main_keyboard(),
        )

    elif data.startswith("retry_pay_"):
        payment_id = data.replace("retry_pay_", "", 1)
        if not re.fullmatch(r"pay_[0-9a-fA-F]{8,64}", payment_id):
            await query.edit_message_text("❌ Некорректный ID заявки.", reply_markup=main_keyboard())
            return

        try:
            rows = await async_sb_get("payments", {"payment_id": f"eq.{payment_id}", "limit": "1"})
        except Exception as exc:
            print(f"[RETRY_PAY] db error for payment_id={payment_id}: {exc}")
            await query.edit_message_text(
                "⚠️ Ошибка базы данных при проверке заявки. Попробуйте позже.",
                reply_markup=main_keyboard(),
            )
            return

        if not isinstance(rows, list) or not rows:
            await query.edit_message_text(
                f"❌ Заявка <code>{payment_id}</code> не найдена.",
                parse_mode="HTML",
                reply_markup=main_keyboard(),
            )
            return

        pay = rows[0]
        if int(pay.get("user_id", -1)) != int(user.id) and (ADMIN_CHAT_ID is None or int(user.id) != ADMIN_CHAT_ID):
            await query.edit_message_text("❌ Нет прав для повторной отправки этой заявки.", reply_markup=main_keyboard())
            return

        if str(pay.get("status")) == "approved":
            await query.edit_message_text(
                f"✅ Заявка <code>{payment_id}</code> уже подтверждена.",
                parse_mode="HTML",
                reply_markup=main_keyboard(),
            )
            return

        t_key = str(pay.get("tariff_key") or "")
        tariff = TARIFFS.get(t_key)
        if not tariff:
            await query.edit_message_text("❌ Неизвестный тариф в заявке.", reply_markup=main_keyboard())
            return

        sent_ok, send_err = await send_admin_payment_notification(
            context.bot,
            payment_id=payment_id,
            target_uid=int(pay.get("user_id")),
            username=pay.get("username"),
            tariff_key=t_key,
            tariff=tariff,
        )
        if sent_ok:
            await query.edit_message_text(
                f"⏳ Уведомление по заявке <code>{payment_id}</code> повторно отправлено на проверку.",
                parse_mode="HTML",
                reply_markup=main_keyboard(),
            )
        else:
            print(f"[RETRY_PAY] still failed for payment_id={payment_id}: {send_err}")
            retry_kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🔁 Повторить отправку", callback_data=f"retry_pay_{payment_id}")],
                    [InlineKeyboardButton("⬅️ В главное меню", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(
                f"⚠️ Повторная отправка заявки <code>{payment_id}</code> пока не удалась. Попробуйте чуть позже.",
                parse_mode="HTML",
                reply_markup=retry_kb,
            )

    elif data.startswith("approve_"):
        if ADMIN_CHAT_ID is None:
            await query.message.reply_text("❌ Подтверждение платежей отключено: не задан ADMIN_CHAT_ID.")
            return
        if user.id != ADMIN_CHAT_ID:
            await query.message.reply_text("❌ Подтверждать оплату может только администратор.")
            return

        try:
            target_uid, key, payment_id = parse_approve_callback_data(data)
            outcome, tariff, sub_row = await asyncio.to_thread(
                approve_payment_idempotent, payment_id, target_uid, key, user.id
            )
        except OperationFailedError as exc:
            print(f"[APPROVE] rejected ({exc.code}): {exc}")
            await query.message.reply_text(
                f"❌ Оплата не подтверждена: {exc.message}",
                parse_mode="HTML",
            )
            return
        except SupabaseError as exc:
            print(f"[APPROVE] db error ({exc.category}): {exc}")
            await query.message.reply_text(
                "⚠️ Ошибка базы данных при подтверждении оплаты. Попробуйте позже.",
                parse_mode="HTML",
            )
            return
        except Exception as exc:
            print(f"[APPROVE] unexpected error: {exc}")
            await query.message.reply_text(
                "❌ Внутренняя ошибка при подтверждении оплаты.",
                parse_mode="HTML",
            )
            return

        if outcome == "already_approved":
            await query.edit_message_text(
                f"ℹ️ Заявка <code>{payment_id}</code> для пользователя <code>{target_uid}</code> уже подтверждена ранее.",
                parse_mode="HTML",
            )
            return

        if isinstance(sub_row, dict):
            await async_sync_vpn_gateway_client(
                user_id=target_uid,
                new_uuid=str(sub_row.get("client_uuid") or ""),
                devices_limit=int(sub_row.get("devices_limit") or tariff["devices"]),
                expires_at=sub_row.get("expires_at"),
                action="upsert",
            )

        await query.edit_message_text(
            f"✅ Подтверждено: <code>{payment_id}</code> -> пользователь <code>{target_uid}</code> (<b>{tariff['full_label']}</b>).",
            parse_mode="HTML",
        )
        try:
            await context.bot.send_message(
                chat_id=target_uid,
                text=f"✅ Подписка активирована: <b>{tariff['full_label']}</b>.",
                parse_mode="HTML",
                reply_markup=main_keyboard(),
            )
        except Exception:
            pass

    elif data == "menu_manage_sub":
        sub_state = await async_fetch_user_sub_state(user.id)
        if sub_state["state"] == "error":
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="back_main")]])
            await query.edit_message_text(
                "⚠️ Временная ошибка при проверке подписки в базе данных. Попробуйте позже.",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return

        sub = sub_state.get("row")
        if sub_state["state"] != "active" or not sub:
            if sub_state["state"] == "expired":
                msg = "⏳ Срок подписки истёк. Продлите тариф, чтобы управлять ключами."
            elif sub_state["state"] == "invalid":
                msg = "⚠️ Срок подписки не задан или повреждён. Обратитесь в поддержку."
            else:
                msg = "❌ Управление подпиской доступно только после покупки подписки."
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("⬅️ Назад", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(msg, parse_mode="HTML", reply_markup=kb)
            return

        status_txt = f"✅ Активна ({format_remaining(sub.get('expires_at'))})"
        await query.edit_message_text(
            f"⚙️ <b>Управление подпиской</b>\n\nСтатус: <b>{status_txt}</b>",
            parse_mode="HTML",
            reply_markup=manage_sub_keyboard(),
        )

    elif data == "rotate_key":
        sub_state = await async_fetch_user_sub_state(user.id)
        if sub_state["state"] == "error":
            await query.edit_message_text(
                "⚠️ Временная ошибка базы данных. Попробуйте позже.",
                reply_markup=manage_sub_keyboard(),
            )
            return
        sub = sub_state.get("row")
        if sub_state["state"] != "active" or not sub:
            await query.edit_message_text(
                "❌ Нужна активная подписка с действующим сроком.",
                reply_markup=manage_sub_keyboard(),
            )
            return

        old_uuid = str(sub.get("client_uuid") or "").strip() or None
        devices_limit = int(sub.get("devices_limit", 4))
        try:
            updated_row = await async_grant_or_extend_sub(
                user.id,
                timedelta(0),
                devices_limit=devices_limit,
                rotate_uuid=True,
            )
        except Exception as exc:
            print(f"[ROTATE] failed for uid={user.id}: {exc}")
            await query.edit_message_text(
                "⚠️ Не удалось перевыпустить ключ и сохранить его в базе данных.",
                reply_markup=manage_sub_keyboard(),
            )
            return

        active_row = updated_row if isinstance(updated_row, dict) else sub
        new_uuid = str(active_row.get("client_uuid") or "").strip()
        synced_ok, sync_status = await async_sync_vpn_gateway_client(
            user_id=user.id,
            new_uuid=new_uuid,
            devices_limit=devices_limit,
            expires_at=active_row.get("expires_at"),
            old_uuid=old_uuid,
            action="rotate",
        )
        new_sub_url = get_personal_sub_url(active_row)
        if not new_sub_url:
            await query.edit_message_text(
                "⚠️ Ключ обновлён в базе, но ссылка подписки недоступна (не задан SUB_GATEWAY_URL или токен).",
                reply_markup=manage_sub_keyboard(),
            )
            return

        sync_note = (
            "✅ Изменения отправлены на VPN-gateway."
            if synced_ok
            else f"⚠️ Внимание: отзыв старого UUID на VPN-gateway не подтверждён ({sync_status})."
        )
        await query.edit_message_text(
            f"🔄 Новый ключ и токен подписки сохранены в базе (срок и лимит устройств {devices_limit} сохранены).\n"
            f"{sync_note}\n\n"
            f"Актуальная ссылка:\n<code>{new_sub_url}</code>",
            parse_mode="HTML",
            reply_markup=manage_sub_keyboard(),
        )

    elif data == "menu_servers":
        sub_state = await async_fetch_user_sub_state(user.id)
        if sub_state["state"] == "error":
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="back_main")]])
            await query.edit_message_text(
                "⚠️ Временная ошибка при проверке подписки. Попробуйте позже.",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return
        if sub_state["state"] != "active":
            msg = (
                "⏳ Подписка истекла. Продлите тариф для доступа к серверам."
                if sub_state["state"] == "expired"
                else "❌ Серверы доступны только при активной подписке."
            )
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("⬅️ Назад", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(msg, parse_mode="HTML", reply_markup=kb)
            return
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="back_main")]])
        await query.edit_message_text(
            "🌐 <b>Серверы</b>\n\n• 🇩🇪 Германия — активен",
            parse_mode="HTML",
            reply_markup=kb,
        )

    elif data == "menu_add_device":
        sub_state = await async_fetch_user_sub_state(user.id)
        if sub_state["state"] == "error":
            kb = InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ Назад", callback_data="menu_manage_sub")]]
            )
            await query.edit_message_text(
                "⚠️ Временная ошибка базы данных. Не удалось проверить подписку.",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return

        sub = sub_state.get("row")
        if sub_state["state"] != "active" or not sub:
            msg = (
                "⏳ Подписка истекла. Оформите или продлите тариф, чтобы получить ссылку и QR-код."
                if sub_state["state"] == "expired"
                else "❌ Доступно только при активной подписке с действующим сроком."
            )
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("⬅️ Назад", callback_data="menu_manage_sub")],
                ]
            )
            await query.edit_message_text(msg, parse_mode="HTML", reply_markup=kb)
            return

        try:
            await async_ensure_sub_credentials(sub, rotate_uuid=False)
        except Exception as exc:
            print(f"[ADD_DEVICE] ensure_sub_credentials failed for uid={user.id}: {exc}")
            await query.edit_message_text(
                "⚠️ Не удалось сохранить токен подписки в базе данных. Попробуйте позже.",
                parse_mode="HTML",
                reply_markup=manage_sub_keyboard(),
            )
            return

        personal_sub_url = get_personal_sub_url(sub)
        if not personal_sub_url:
            await query.edit_message_text(
                "❌ Не удалось сформировать ссылку подписки (проверьте SUB_GATEWAY_URL).",
                parse_mode="HTML",
                reply_markup=manage_sub_keyboard(),
            )
            return

        happ_link = build_happ_deeplink(personal_sub_url)
        devices_limit = sub.get("devices_limit", 4)
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📲 Перейти в Happ", url=happ_link)],
                [InlineKeyboardButton("⬅️ Назад", callback_data="menu_manage_sub")],
            ]
        )

        qr_bytes = await asyncio.to_thread(generate_qr_png_bytes, happ_link)
        if qr_bytes:
            caption_qr = (
                f"📲 <b>QR-код и ссылка для HAPP (Германия)</b>\n"
                f"Лимит устройств по тарифу: <b>{devices_limit}</b>\n\n"
                f"Ссылка подписки (для ручного копирования):\n<code>{personal_sub_url}</code>"
            )
            await query.message.reply_photo(
                photo=InputFile(io.BytesIO(qr_bytes), filename="maestro_happ_qr.png"),
                caption=caption_qr,
                parse_mode="HTML",
                reply_markup=kb,
            )
        else:
            caption_fallback = (
                f"📲 <b>Подключение в HAPP (Германия)</b>\n"
                f"Лимит устройств по тарифу: <b>{devices_limit}</b>\n"
                f"<i>QR-код не сформирован — скопируйте ссылку подписки ниже:</i>\n\n"
                f"Ссылка подписки:\n<code>{personal_sub_url}</code>\n"
                f"Ссылка HAPP:\n<code>{happ_link}</code>"
            )
            await query.message.reply_text(
                caption_fallback,
                parse_mode="HTML",
                reply_markup=kb,
            )

    elif data == "menu_promo":
        sub_state = await async_fetch_user_sub_state(user.id)
        if sub_state["state"] == "error":
            kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="back_main")]])
            await query.edit_message_text(
                "⚠️ Временная ошибка базы данных. Попробуйте позже.",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return
        if sub_state["state"] != "active":
            msg = (
                "⏳ Подписка истекла. Промокоды доступны только при активной подписке."
                if sub_state["state"] == "expired"
                else "❌ Промокод доступен только с активной подпиской."
            )
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("⬅️ Назад", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(msg, parse_mode="HTML", reply_markup=kb)
            return
        context.user_data["awaiting_promo"] = True
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="back_main")]])
        await query.edit_message_text("🎁 Отправьте промокод одним сообщением:", reply_markup=kb)

    elif data == "back_main":
        context.user_data["awaiting_promo"] = False
        sub_state = await async_fetch_user_sub_state(user.id)
        await query.edit_message_text(
            build_start_text(user.id, sub_state),
            parse_mode="HTML",
            reply_markup=main_keyboard(),
        )


async def text_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = (update.message.text or "").strip()

    if context.user_data.get("awaiting_promo"):
        context.user_data["awaiting_promo"] = False
        _, msg = await async_redeem_promo_code(user.id, text)
        await update.message.reply_text(msg, reply_markup=main_keyboard())
        return

    await update.message.reply_text("Выберите действие в меню:", reply_markup=main_keyboard())


async def keepalive_loop(url: str, interval_seconds: int = 240):
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(requests.get, url, timeout=10)
        except Exception as exc:
            print(f"[KEEPALIVE] ping warning: {exc}")


async def post_init(application: Application):
    commands = [
        BotCommand("start", "Главное меню и статус подписки"),
        BotCommand("sub", "Выдать или продлить подписку (админ)"),
        BotCommand("retry_pay", "Повторить уведомление по заявке (админ)"),
    ]
    try:
        await application.bot.set_my_commands(commands)
    except Exception as exc:
        print(f"[BOT] set_my_commands error: {exc}")

    if RENDER_KEEPALIVE_URL:
        asyncio.create_task(keepalive_loop(RENDER_KEEPALIVE_URL, interval_seconds=240))


def verify_telegram_init_data(init_data: str, bot_token: str, max_age_seconds: int = 86400) -> dict | None:
    if not isinstance(init_data, str) or not init_data.strip() or not bot_token:
        return None
    try:
        raw_pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    except Exception:
        return None

    seen_keys: set[str] = set()
    pairs: dict[str, str] = {}
    for k, v in raw_pairs:
        if k in seen_keys:
            return None
        seen_keys.add(k)
        pairs[k] = v

    received_hash = pairs.pop("hash", None)
    if not received_hash or not isinstance(received_hash, str):
        return None

    auth_date_raw = pairs.get("auth_date")
    if not auth_date_raw or not auth_date_raw.isdigit():
        return None
    auth_ts = int(auth_date_raw)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    if now_ts - auth_ts > max_age_seconds or auth_ts - now_ts > 60:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash.lower()):
        return None

    user_raw = pairs.get("user")
    if not user_raw:
        return None
    try:
        user_obj = json.loads(user_raw)
    except Exception:
        return None
    if not isinstance(user_obj, dict):
        return None
    uid = user_obj.get("id")
    if isinstance(uid, bool) or not isinstance(uid, int) or uid <= 0:
        return None
    return user_obj


def build_miniapp_session_payload(init_data: str, bot_token: str | None = None) -> tuple[int, dict]:
    token = (bot_token if bot_token is not None else BOT_TOKEN).strip()
    user_obj = verify_telegram_init_data(init_data, token)
    if not user_obj:
        return 401, {"valid": False, "error": "invalid_or_expired_init_data"}

    user_id = int(user_obj["id"])
    sub_state = fetch_user_sub_state(user_id)
    state = sub_state.get("state")

    if state == "error":
        return 503, {
            "valid": True,
            "user_id": user_id,
            "sub_state": "error",
            "subscription": None,
            "error": "database_error",
        }

    row = sub_state.get("row") or {}
    if state != "active" or not row:
        return 200, {
            "valid": True,
            "user_id": user_id,
            "sub_state": state,
            "subscription": {
                "is_active": False,
                "expires_at": row.get("expires_at") if state == "expired" else None,
                "devices_limit": int(row.get("devices_limit") or 4),
                "sub_token": None,
            },
        }

    return 200, {
        "valid": True,
        "user_id": user_id,
        "sub_state": "active",
        "subscription": {
            "is_active": True,
            "expires_at": row.get("expires_at"),
            "devices_limit": int(row.get("devices_limit") or 4),
            "sub_token": (row.get("sub_token") or "").strip() or None,
        },
    }


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set in environment")

    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("sub", sub_grant_cmd))
    app.add_handler(CommandHandler("retry_pay", retry_notify_cmd))
    app.add_handler(CommandHandler("minigame", minigame_removed_cmd))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_handler))
    print("Maestro VPN bot started...")
    app.run_polling()


if __name__ == "__main__":
    main()
