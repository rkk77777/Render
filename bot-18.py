import asyncio
import os
import re
import uuid
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
import requests
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    WebAppInfo,
    BotCommand,
)
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)


def clean_url(raw: str, default: str) -> str:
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
SUPABASE_URL = clean_url(
    os.environ.get("SUPABASE_URL", ""),
    "https://eccfkiuynfuaawilsulu.supabase.co",
)
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
MINI_APP_URL = clean_url(
    os.environ.get("MINI_APP_URL", ""),
    "https://rkk77777.github.io/MaestroVPN/",
) + "/"
SUB_GATEWAY_URL = clean_url(
    os.environ.get("SUB_GATEWAY_URL", ""),
    "https://s-25411.de21.h1cloud.click",
)
RENDER_KEEPALIVE_URL = clean_url(
    os.environ.get("RENDER_EXTERNAL_URL", "") or os.environ.get("KEEPALIVE_URL", ""),
    "",
)
ADMIN_CHAT_ID = int(os.environ.get("ADMIN_CHAT_ID", "5922226163"))
SUPPORT_URL = os.environ.get("SUPPORT_URL", "").strip() or f"tg://user?id={ADMIN_CHAT_ID}"

VLESS_HOST = os.environ.get("VLESS_HOST", "s-25411.de21.h1cloud.click")
VLESS_PORT = os.environ.get("VLESS_PORT", "443")
VLESS_SNI = os.environ.get("VLESS_SNI", "www.microsoft.com")
VLESS_PBK = os.environ.get("VLESS_PBK", "YOUR_PUBLIC_KEY")
VLESS_SID = os.environ.get("VLESS_SID", "YOUR_SHORT_ID")
VLESS_FP = os.environ.get("VLESS_FP", "chrome")
VLESS_FLOW = os.environ.get("VLESS_FLOW", "xtls-rprx-vision")

TARIFFS = {
    "1m": {"label": "1 месяц", "full_label": "1 месяц — 120 ₽", "days": 30, "devices": 4, "price": 120},
    "3m": {"label": "3 месяца", "full_label": "3 месяца — 299 ₽", "days": 90, "devices": 4, "price": 299},
    "6m": {"label": "6 месяцев", "full_label": "6 месяцев — 539 ₽", "days": 180, "devices": 4, "price": 539},
    "12m": {"label": "12 месяцев", "full_label": "12 месяцев — 999 ₽", "days": 365, "devices": 5, "price": 999},
}

INITIAL_PROMO_CODES = {
    "Maestro7378": {"max_uses": 10, "used_count": 0, "bonus_days": 1},
    "Maestro5burger": {"max_uses": 10, "used_count": 0, "bonus_days": 1},
    "Maestro🍔": {"max_uses": 10, "used_count": 0, "bonus_days": 1},
}


def sb_headers():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }


def sb_get(table: str, params: dict):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    r = requests.get(url, headers=sb_headers(), params=params, timeout=15)
    r.raise_for_status()
    return r.json()


def sb_upsert(table: str, payload: dict, on_conflict: str = "user_id"):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    params = {"on_conflict": on_conflict} if on_conflict else {}
    r = requests.post(url, headers=sb_headers(), params=params, json=payload, timeout=15)
    r.raise_for_status()
    return r.json()


def sb_patch(table: str, match_params: dict, payload: dict):
    url = f"{SUPABASE_URL}/rest/v1/{table}"
    r = requests.patch(url, headers=sb_headers(), params=match_params, json=payload, timeout=15)
    r.raise_for_status()
    return r.json()


def build_payment_instruction_text(tariff: dict) -> str:
    return (
        "Чтобы оплатить тариф, осуществите перевод по номеру карты  «2202208903979541»\n"
        "Указав Telegram ID в сообщениях.\n"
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


def format_remaining(exp_raw: str | None) -> str:
    if not exp_raw:
        return ""
    try:
        exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        diff = exp_dt - now
        if diff.total_seconds() <= 0:
            return ""
        days = diff.days
        hours = diff.seconds // 3600
        minutes = (diff.seconds % 3600) // 60
        msk_dt = exp_dt.astimezone(timezone(timedelta(hours=3)))
        return f"{msk_dt.strftime('%d.%m.%Y %H:%M')} МСК (осталось {days}д {hours}ч {minutes}м)"
    except Exception:
        return ""


def get_user_sub(user_id: int):
    try:
        rows = sb_get("vpn_subscriptions", {"user_id": f"eq.{user_id}", "limit": "1"})
        if rows:
            row = rows[0]
            exp_raw = row.get("expires_at")
            is_active = bool(row.get("is_active"))
            if exp_raw:
                exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt <= datetime.now(timezone.utc):
                    is_active = False
            row["is_active"] = is_active
            return row
    except Exception as e:
        print("Sub fetch error:", e)
    return None


def ensure_sub_credentials(sub_row: dict, rotate_uuid: bool = False) -> tuple[str, str]:
    client_uuid = sub_row.get("client_uuid")
    sub_token = sub_row.get("sub_token")
    changed = False

    if not client_uuid or rotate_uuid:
        client_uuid = str(uuid.uuid4())
        changed = True
    if not sub_token or rotate_uuid:
        sub_token = secrets.token_urlsafe(24)
        changed = True

    if changed and sub_row.get("user_id") is not None:
        try:
            sb_patch(
                "vpn_subscriptions",
                {"user_id": f"eq.{sub_row['user_id']}"},
                {"client_uuid": client_uuid, "sub_token": sub_token},
            )
        except Exception as e:
            print("Credential patch error:", e)

    return client_uuid, sub_token


def grant_or_extend_sub(user_id: int, delta: timedelta, devices_limit: int = 4, rotate_uuid: bool = False):
    now = datetime.now(timezone.utc)
    current = get_user_sub(user_id)
    base_dt = now
    client_uuid = (current or {}).get("client_uuid")
    sub_token = (current or {}).get("sub_token")

    if not client_uuid or rotate_uuid:
        client_uuid = str(uuid.uuid4())
    if not sub_token or rotate_uuid:
        sub_token = secrets.token_urlsafe(24)

    if current and current.get("expires_at"):
        try:
            existing_dt = datetime.fromisoformat(current["expires_at"].replace("Z", "+00:00"))
            if existing_dt.tzinfo is None:
                existing_dt = existing_dt.replace(tzinfo=timezone.utc)
            if existing_dt > now:
                base_dt = existing_dt
        except Exception:
            pass

    new_exp = (base_dt + delta).isoformat()
    fields = {
        "is_active": True,
        "expires_at": new_exp,
        "devices_limit": devices_limit,
        "client_uuid": client_uuid,
        "sub_token": sub_token,
    }

    if current:
        patched = sb_patch("vpn_subscriptions", {"user_id": f"eq.{user_id}"}, fields)
        if patched:
            return patched[0] if isinstance(patched, list) else patched
        return {**current, **fields}

    payload = {"user_id": user_id, **fields}
    created = sb_upsert("vpn_subscriptions", payload, on_conflict="user_id")
    return created[0] if isinstance(created, list) and created else created


def get_personal_sub_url(sub_row: dict) -> str:
    token = sub_row.get("sub_token")
    if token:
        return f"{SUB_GATEWAY_URL}/sub/{token}"
    return ""


def redeem_promo_code(user_id: int, raw_code: str):
    code_key = raw_code.strip()
    if not code_key:
        return False, "Введите промокод."

    current_sub = get_user_sub(user_id)
    if not current_sub or not current_sub.get("is_active"):
        return False, "Доступно только с активной подпиской."

    devices_limit = int(current_sub.get("devices_limit", 4))

    try:
        rows = sb_get("promo_codes", {"code": f"eq.{code_key}", "limit": "1"})
        if rows:
            promo = rows[0]
            max_uses = int(promo.get("max_uses", 10))
            used_count = int(promo.get("used_count", 0))
            bonus_days = int(promo.get("bonus_days", 1))

            if used_count >= max_uses:
                return False, "Лимит активаций кода исчерпан."

            redemptions = sb_get(
                "promo_redemptions",
                {"code": f"eq.{code_key}", "user_id": f"eq.{user_id}", "limit": "1"},
            )
            if redemptions:
                return False, "Этот код уже активирован."

            sb_patch("promo_codes", {"code": f"eq.{code_key}"}, {"used_count": used_count + 1})
            sb_upsert("promo_redemptions", {"code": code_key, "user_id": user_id}, on_conflict="code,user_id")
            grant_or_extend_sub(user_id, timedelta(days=bonus_days), devices_limit=devices_limit)
            return True, f"Начислено +{bonus_days} дн. Устройств: {devices_limit}."
    except Exception as e:
        print("Supabase promo fallback:", e)

    matched_key = next((k for k in INITIAL_PROMO_CODES if k.lower() == code_key.lower()), None)
    if not matched_key:
        return False, "Код не найден."

    info = INITIAL_PROMO_CODES[matched_key]
    if info["used_count"] >= info["max_uses"]:
        return False, "Лимит активаций кода исчерпан."

    used_users = info.setdefault("users", set())
    if user_id in used_users:
        return False, "Этот код уже активирован."

    used_users.add(user_id)
    info["used_count"] += 1
    grant_or_extend_sub(user_id, timedelta(days=info["bonus_days"]), devices_limit=devices_limit)
    return True, f"Начислено +{info['bonus_days']} дн. Устройств: {devices_limit}."


def build_qr_url(data: str) -> str:
    return f"https://api.qrserver.com/v1/create-qr-code/?size=400x400&data={quote(data, safe='')}"


def build_happ_deeplink(sub_url: str) -> str:
    return f"happ://add/{quote(sub_url, safe='')}"


def get_support_url() -> str:
    env_support = os.environ.get("SUPPORT_URL", "").strip()
    if env_support:
        return env_support
    return f"tg://user?id={ADMIN_CHAT_ID}"


def main_keyboard():
    support_link = get_support_url()
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📱 Открыть приложение", web_app=WebAppInfo(url=MINI_APP_URL))],
            [
                InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs"),
                InlineKeyboardButton("⚙️ Управление подпиской", callback_data="menu_manage_sub"),
            ],
            [
                InlineKeyboardButton("🎁 Промокод", callback_data="menu_promo"),
                InlineKeyboardButton("🌐 Серверы", callback_data="menu_servers"),
            ],
            [InlineKeyboardButton("🆘 Поддержка", url=support_link)],
        ]
    )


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


def build_start_text(user_id: int, sub: dict | None) -> str:
    if sub and sub.get("is_active"):
        rem = format_remaining(sub.get("expires_at"))
        status_line = f"📊 Статус: ✅ Активна до {rem or str(sub.get('expires_at', ''))[:10]} | Устройств: {sub.get('devices_limit', 4)}"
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
    sub = get_user_sub(user.id)
    text = build_start_text(user.id, sub)
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=main_keyboard())


async def sub_grant_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sender = update.effective_user
    if ADMIN_CHAT_ID and sender.id != ADMIN_CHAT_ID:
        await update.message.reply_text(
            f"Команда /sub доступна только администратору. Ваш ID: <code>{sender.id}</code>, ADMIN_CHAT_ID: <code>{ADMIN_CHAT_ID}</code>",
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
    current = get_user_sub(target_uid)
    current_devices = int((current or {}).get("devices_limit", 4))
    delta, devices = parse_sub_args(args[1:], default_devices=current_devices)

    if delta.total_seconds() <= 0:
        await update.message.reply_text(
            "Укажите время больше нуля, например: <code>/sub 5922226163 1d 1h 1m</code> или <code>/sub 5922226163 7 4</code>",
            parse_mode="HTML",
        )
        return

    try:
        row = grant_or_extend_sub(target_uid, delta=delta, devices_limit=devices)
    except Exception as e:
        await update.message.reply_text(
            f"Ошибка при сохранении подписки в Supabase: <code>{e}</code>",
            parse_mode="HTML",
        )
        return

    exp_str = format_remaining(row.get("expires_at") if isinstance(row, dict) else (row[0].get("expires_at") if row else None))

    await update.message.reply_text(
        f"✅ Подписка выдана пользователю <code>{target_uid}</code>\n"
        f"Срок: <b>{exp_str or 'активна'}</b>\n"
        f"Устройств: <b>{devices}</b>",
        parse_mode="HTML",
    )
    try:
        await context.bot.send_message(
            chat_id=target_uid,
            text=f"✅ Подписка активирована!\nДействует до: <b>{exp_str or 'активна'}</b>\nУстройств: <b>{devices}</b>",
            parse_mode="HTML",
            reply_markup=main_keyboard(),
        )
    except Exception:
        pass


async def minigame_removed_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Команда /minigame отключена.",
        reply_markup=main_keyboard(),
    )


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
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
        key = data.replace("buy_", "")
        tariff = TARIFFS.get(key)
        if not tariff:
            return
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🆘 Поддержка", url=support_link)],
                [InlineKeyboardButton("✅ Я оплатил", callback_data=f"paid_{key}")],
                [InlineKeyboardButton("⬅️ Назад к тарифам", callback_data="menu_tariffs")],
            ]
        )
        await query.edit_message_text(
            build_payment_instruction_text(tariff),
            reply_markup=kb,
        )

    elif data.startswith("paid_"):
        key = data.replace("paid_", "")
        tariff = TARIFFS.get(key, TARIFFS["1m"])
        if ADMIN_CHAT_ID:
            admin_kb = InlineKeyboardMarkup(
                [[InlineKeyboardButton("✅ Подтвердить", callback_data=f"approve_{user.id}_{key}")]]
            )
            await context.bot.send_message(
                chat_id=ADMIN_CHAT_ID,
                text=(
                    f"Заявка от @{user.username or user.id} (ID: <code>{user.id}</code>)\n"
                    f"Тариф: <b>{tariff['full_label']}</b>"
                ),
                parse_mode="HTML",
                reply_markup=admin_kb,
            )
        await query.edit_message_text(
            "⏳ Заявка отправлена на проверку.",
            reply_markup=main_keyboard(),
        )

    elif data.startswith("approve_"):
        parts = data.split("_")
        target_uid = int(parts[1])
        key = parts[2]
        tariff = TARIFFS.get(key, TARIFFS["1m"])
        grant_or_extend_sub(target_uid, timedelta(days=tariff["days"]), devices_limit=tariff["devices"])
        await query.edit_message_text(f"✅ Выдано пользователю {target_uid}.")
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
        sub = get_user_sub(user.id)
        if not sub or not sub.get("is_active"):
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("⬅️ Назад", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(
                "❌ Управление подпиской доступно только после покупки подписки.",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return

        status_txt = f"✅ Активна ({format_remaining(sub.get('expires_at')) or str(sub.get('expires_at', ''))[:10]})"
        await query.edit_message_text(
            f"⚙️ <b>Управление подпиской</b>\n\nСтатус: <b>{status_txt}</b>",
            parse_mode="HTML",
            reply_markup=manage_sub_keyboard(),
        )

    elif data == "rotate_key":
        sub = get_user_sub(user.id)
        if not sub or not sub.get("is_active"):
            await query.edit_message_text(
                "❌ Нужна активная подписка.",
                reply_markup=manage_sub_keyboard(),
            )
            return
        grant_or_extend_sub(user.id, timedelta(0), devices_limit=int(sub.get("devices_limit", 4)), rotate_uuid=True)
        await query.edit_message_text(
            "🔄 Код подписки перевыпущен. Добавьте подписку заново в Happ.",
            reply_markup=manage_sub_keyboard(),
        )

    elif data == "menu_servers":
        sub = get_user_sub(user.id)
        if not sub or not sub.get("is_active"):
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("⬅️ Назад", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(
                "❌ Серверы доступны только при активной подписке.",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="back_main")]])
        await query.edit_message_text("🌐 <b>Серверы</b>\n\n• 🇩🇪 Германия — активен", parse_mode="HTML", reply_markup=kb)

    elif data == "menu_add_device":
        sub = get_user_sub(user.id)
        if not sub or not sub.get("is_active"):
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("⬅️ Назад", callback_data="menu_manage_sub")],
                ]
            )
            await query.edit_message_text(
                "❌ Добавление устройства доступно только при активной подписке.",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return

        ensure_sub_credentials(sub, rotate_uuid=False)
        personal_sub_url = get_personal_sub_url(sub)
        if not personal_sub_url:
            await query.edit_message_text(
                "❌ Не удалось сформировать ссылку подписки. Попробуйте перевыпустить код.",
                parse_mode="HTML",
                reply_markup=manage_sub_keyboard(),
            )
            return

        happ_link = build_happ_deeplink(personal_sub_url)
        qr_img_url = build_qr_url(happ_link)
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("📲 Перейти в Happ", url=happ_link)],
                [InlineKeyboardButton("⬅️ Назад", callback_data="menu_manage_sub")],
            ]
        )
        caption_text = (
            f"📲 <b>Добавление устройства (Германия)</b>\n"
            f"Устройств: <b>{sub.get('devices_limit', 4)}</b>\n\n"
            f"Ссылка подписки:\n<code>{personal_sub_url}</code>\n\n"
            f"Если кнопка «Перейти в Happ» не открыла приложение на iPhone — скопируйте ссылку выше и вставьте в Happ или Safari."
        )
        try:
            await query.message.reply_photo(
                photo=qr_img_url,
                caption=caption_text,
                parse_mode="HTML",
                reply_markup=kb,
            )
        except Exception as e:
            print("QR photo send fallback:", e)
            await query.message.reply_text(
                caption_text,
                parse_mode="HTML",
                reply_markup=kb,
            )

    elif data == "menu_promo":
        sub = get_user_sub(user.id)
        if not sub or not sub.get("is_active"):
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("💳 Тарифы", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("⬅️ Назад", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(
                "❌ Промокод доступен только с активной подпиской.",
                parse_mode="HTML",
                reply_markup=kb,
            )
            return
        context.user_data["awaiting_promo"] = True
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Назад", callback_data="back_main")]])
        await query.edit_message_text("🎁 Отправьте промокод одним сообщением:", reply_markup=kb)

    elif data == "back_main":
        context.user_data["awaiting_promo"] = False
        sub = get_user_sub(user.id)
        await query.edit_message_text(
            build_start_text(user.id, sub),
            parse_mode="HTML",
            reply_markup=main_keyboard(),
        )


async def text_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = (update.message.text or "").strip()

    if context.user_data.get("awaiting_promo"):
        context.user_data["awaiting_promo"] = False
        _, msg = redeem_promo_code(user.id, text)
        await update.message.reply_text(msg, reply_markup=main_keyboard())
        return

    await update.message.reply_text("Выберите действие в меню:", reply_markup=main_keyboard())


async def keepalive_loop(url: str, interval_seconds: int = 240):
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await asyncio.to_thread(requests.get, url, timeout=10)
        except Exception as e:
            print("Keepalive ping error:", e)


async def post_init(application: Application):
    commands = [
        BotCommand("start", "Главное меню и статус подписки"),
        BotCommand("sub", "Выдать или продлить подписку (админ)"),
    ]
    try:
        await application.bot.set_my_commands(commands)
    except Exception as e:
        print("set_my_commands error:", e)

    if RENDER_KEEPALIVE_URL:
        asyncio.create_task(keepalive_loop(RENDER_KEEPALIVE_URL, interval_seconds=240))


def main():
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("sub", sub_grant_cmd))
    app.add_handler(CommandHandler("minigame", minigame_removed_cmd))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_handler))
    print("Maestro VPN bot started...")
    app.run_polling()


if __name__ == "__main__":
    main()
