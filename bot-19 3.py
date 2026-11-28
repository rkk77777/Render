import asyncio
import os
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
)
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "9271929223:AAHnACIx62BNPGLTrn4fjnoirasulH65lTk")
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://eccfkiuynfuaawilsulu.supabase.co").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
MINI_APP_URL = os.environ.get("MINI_APP_URL", "https://rkk77777.github.io/MaestroVPN/")
SUB_GATEWAY_URL = os.environ.get("SUB_GATEWAY_URL", "https://s-25411.de21.h1cloud.click").rstrip("/")
ADMIN_CHAT_ID = int(os.environ.get("ADMIN_CHAT_ID", "5922226163"))

VLESS_HOST = os.environ.get("VLESS_HOST", "s-25411.de21.h1cloud.click")
VLESS_PORT = os.environ.get("VLESS_PORT", "443")
VLESS_SNI = os.environ.get("VLESS_SNI", "www.microsoft.com")
VLESS_PBK = os.environ.get("VLESS_PBK", "YOUR_PUBLIC_KEY")
VLESS_SID = os.environ.get("VLESS_SID", "YOUR_SHORT_ID")
VLESS_FP = os.environ.get("VLESS_FP", "chrome")
VLESS_FLOW = os.environ.get("VLESS_FLOW", "xtls-rprx-vision")

TARIFFS = {
    "1m": {"label": "1 месяц — 120 ₽", "days": 30, "devices": 4, "price": 120},
    "3m": {"label": "3 месяца — 299 ₽", "days": 90, "devices": 4, "price": 299},
    "6m": {"label": "6 месяцев — 539 ₽", "days": 180, "devices": 4, "price": 539},
    "12m": {"label": "12 месяцев — 999 ₽", "days": 365, "devices": 5, "price": 999},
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


def build_personal_vless_uri(client_uuid: str, label: str = "Германия • Maestro VPN") -> str:
    params = (
        f"type=tcp&security=reality&flow={quote(VLESS_FLOW)}"
        f"&pbk={quote(VLESS_PBK)}&fp={quote(VLESS_FP)}&sni={quote(VLESS_SNI)}"
        f"&sid={quote(VLESS_SID)}&spx=%2F"
    )
    return f"vless://{client_uuid}@{VLESS_HOST}:{VLESS_PORT}?{params}#{quote(label)}"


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


def extend_user_sub(user_id: int, days: int, devices_limit: int, rotate_uuid: bool = False):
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

    new_exp = (base_dt + timedelta(days=days)).isoformat()
    payload = {
        "user_id": user_id,
        "is_active": True,
        "expires_at": new_exp,
        "devices_limit": devices_limit,
        "client_uuid": client_uuid,
        "sub_token": sub_token,
    }
    return sb_upsert("vpn_subscriptions", payload, on_conflict="user_id")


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
        return False, "Работает только с подпиской. Сначала оформите активный тариф."

    devices_limit = int(current_sub.get("devices_limit", 4))

    try:
        rows = sb_get("promo_codes", {"code": f"eq.{code_key}", "limit": "1"})
        if rows:
            promo = rows[0]
            max_uses = int(promo.get("max_uses", 10))
            used_count = int(promo.get("used_count", 0))
            bonus_days = int(promo.get("bonus_days", 1))

            if used_count >= max_uses:
                return False, "Количество кодов исчерпано."

            redemptions = sb_get(
                "promo_redemptions",
                {"code": f"eq.{code_key}", "user_id": f"eq.{user_id}", "limit": "1"},
            )
            if redemptions:
                return False, "Вы уже использовали этот код."

            sb_patch("promo_codes", {"code": f"eq.{code_key}"}, {"used_count": used_count + 1})
            sb_upsert("promo_redemptions", {"code": code_key, "user_id": user_id}, on_conflict="code,user_id")
            extend_user_sub(user_id, days=bonus_days, devices_limit=devices_limit)
            return True, f"Код активирован! Начислен +{bonus_days} дн. подписки (устройства без изменений: {devices_limit})."
    except Exception as e:
        print("Supabase promo fallback:", e)

    matched_key = next((k for k in INITIAL_PROMO_CODES if k.lower() == code_key.lower()), None)
    if not matched_key:
        return False, "Код не найден или недействителен."

    info = INITIAL_PROMO_CODES[matched_key]
    if info["used_count"] >= info["max_uses"]:
        return False, "Количество кодов исчерпано."

    used_users = info.setdefault("users", set())
    if user_id in used_users:
        return False, "Вы уже использовали этот код."

    used_users.add(user_id)
    info["used_count"] += 1
    extend_user_sub(user_id, days=info["bonus_days"], devices_limit=devices_limit)
    return True, (
        f"Код активирован! Начислен +{info['bonus_days']} дн. подписки "
        f"(устройства без изменений: {devices_limit}). "
        f"Использований: {info['used_count']}/{info['max_uses']}."
    )


def build_qr_url(data: str) -> str:
    return f"https://api.qrserver.com/v1/create-qr-code/?size=400x400&data={quote(data, safe='')}"


def build_happ_deeplink(sub_url: str) -> str:
    return f"happ://add/{quote(sub_url, safe='')}"


def main_keyboard():
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Открыть Maestro VPN", web_app=WebAppInfo(url=MINI_APP_URL))],
            [
                InlineKeyboardButton("Тарифы", callback_data="menu_tariffs"),
                InlineKeyboardButton("Серверы", callback_data="menu_servers"),
            ],
            [
                InlineKeyboardButton("Добавить устройство / QR", callback_data="menu_add_device"),
                InlineKeyboardButton("Перевыпустить ключ", callback_data="rotate_key"),
            ],
            [InlineKeyboardButton("Ввести код", callback_data="menu_promo")],
        ]
    )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    sub = get_user_sub(user.id)
    if sub and sub.get("is_active"):
        status_text = f"Активна до: {str(sub.get('expires_at', ''))[:10]} | Устройств: {sub.get('devices_limit', 4)}"
    else:
        status_text = "Неактивна"

    text = (
        f"<b>Maestro VPN</b>\n\n"
        f"Статус подписки: <b>{status_text}</b>\n"
        f"Сервер: <b>Германия</b> (личный UUID на каждого пользователя)\n"
        f"Промокоды: <b>работает только с подпиской</b> (+1 день, лимит устройств не меняется)"
    )
    await update.message.reply_text(text, parse_mode="HTML", reply_markup=main_keyboard())


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user = query.from_user

    if data == "menu_tariffs":
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("1 мес — 120 ₽ (4 устр.)", callback_data="buy_1m")],
                [InlineKeyboardButton("3 мес — 299 ₽ (4 устр.)", callback_data="buy_3m")],
                [InlineKeyboardButton("6 мес — 539 ₽ (4 устр.)", callback_data="buy_6m")],
                [InlineKeyboardButton("12 мес — 999 ₽ (5 устр.)", callback_data="buy_12m")],
                [InlineKeyboardButton("« Назад", callback_data="back_main")],
            ]
        )
        await query.edit_message_text(
            "<b>Тарифы Maestro VPN</b>\n\n"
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
                [InlineKeyboardButton("Я оплатил", callback_data=f"paid_{key}")],
                [InlineKeyboardButton("« Назад к тарифам", callback_data="menu_tariffs")],
            ]
        )
        await query.edit_message_text(
            f"<b>Оплата тарифа: {tariff['label']}</b>\n"
            f"Лимит устройств: <b>{tariff['devices']}</b>\n\n"
            f"После оплаты нажмите «Я оплатил» — система выдаст персональный UUID и токен подписки.",
            parse_mode="HTML",
            reply_markup=kb,
        )

    elif data.startswith("paid_"):
        key = data.replace("paid_", "")
        tariff = TARIFFS.get(key, TARIFFS["1m"])
        if ADMIN_CHAT_ID:
            admin_kb = InlineKeyboardMarkup(
                [[InlineKeyboardButton("Подтвердить выдачу", callback_data=f"approve_{user.id}_{key}")]]
            )
            await context.bot.send_message(
                chat_id=ADMIN_CHAT_ID,
                text=(
                    f"Заявка от @{user.username or user.id} (ID: <code>{user.id}</code>)\n"
                    f"Тариф: <b>{tariff['label']}</b>"
                ),
                parse_mode="HTML",
                reply_markup=admin_kb,
            )
        await query.edit_message_text(
            "Заявка отправлена. Личный ключ активируется после подтверждения платежа.",
            reply_markup=main_keyboard(),
        )

    elif data.startswith("approve_"):
        parts = data.split("_")
        target_uid = int(parts[1])
        key = parts[2]
        tariff = TARIFFS.get(key, TARIFFS["1m"])
        extend_user_sub(target_uid, days=tariff["days"], devices_limit=tariff["devices"])
        await query.edit_message_text(f"Подписка и личный UUID выданы пользователю {target_uid}.")
        try:
            await context.bot.send_message(
                chat_id=target_uid,
                text=f"Подписка активирована! Тариф: <b>{tariff['label']}</b>. Персональный доступ готов.",
                parse_mode="HTML",
                reply_markup=main_keyboard(),
            )
        except Exception:
            pass

    elif data == "rotate_key":
        sub = get_user_sub(user.id)
        if not sub or not sub.get("is_active"):
            await query.edit_message_text(
                "Перевыпуск ключа доступен только при активной подписке.",
                reply_markup=main_keyboard(),
            )
            return
        extend_user_sub(user.id, days=0, devices_limit=int(sub.get("devices_limit", 4)), rotate_uuid=True)
        await query.edit_message_text(
            "Личный UUID и токен подписки перевыпущены! Старая ссылка больше не работает — добавьте подписку заново в Happ.",
            reply_markup=main_keyboard(),
        )

    elif data == "menu_servers":
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("« Назад", callback_data="back_main")]])
        await query.edit_message_text("<b>Доступные серверы</b>\n\n• 🇩🇪 Германия — активен", parse_mode="HTML", reply_markup=kb)

    elif data == "menu_add_device":
        sub = get_user_sub(user.id)
        if not sub or not sub.get("is_active") or not sub.get("sub_token"):
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("Выбрать тариф", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("Ввести код", callback_data="menu_promo")],
                    [InlineKeyboardButton("« Назад", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(
                "QR-код и доступ к серверу открываются только при активной подписке.",
                reply_markup=kb,
            )
            return

        personal_sub_url = get_personal_sub_url(sub)
        happ_link = build_happ_deeplink(personal_sub_url)
        qr_img_url = build_qr_url(happ_link)
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("Перейти в Happ", url=happ_link)],
                [InlineKeyboardButton("« Назад", callback_data="back_main")],
            ]
        )
        await query.message.reply_photo(
            photo=qr_img_url,
            caption=(
                f"<b>Персональный QR-код (Германия)</b>\n"
                f"Лимит устройств: <b>{sub.get('devices_limit', 4)}</b>\n"
                f"При утечке ключа нажмите «Перевыпустить ключ»."
            ),
            parse_mode="HTML",
            reply_markup=kb,
        )

    elif data == "menu_promo":
        sub = get_user_sub(user.id)
        if not sub or not sub.get("is_active"):
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("Выбрать тариф", callback_data="menu_tariffs")],
                    [InlineKeyboardButton("« Назад", callback_data="back_main")],
                ]
            )
            await query.edit_message_text(
                "Работает только с подпиской. Сначала оформите активный тариф.",
                reply_markup=kb,
            )
            return
        context.user_data["awaiting_promo"] = True
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("« Назад", callback_data="back_main")]])
        await query.edit_message_text("Работает только с подпиской. Отправьте код одним сообщением:", reply_markup=kb)

    elif data == "back_main":
        context.user_data["awaiting_promo"] = False
        await query.edit_message_text("<b>Maestro VPN</b>\nВыберите действие:", parse_mode="HTML", reply_markup=main_keyboard())


async def text_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = (update.message.text or "").strip()

    if context.user_data.get("awaiting_promo"):
        context.user_data["awaiting_promo"] = False
        ok, msg = redeem_promo_code(user.id, text)
        await update.message.reply_text(msg, reply_markup=main_keyboard())
        return

    await update.message.reply_text("Используйте меню ниже:", reply_markup=main_keyboard())


def main():
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_handler))
    print("Protected Maestro VPN bot started...")
    app.run_polling()


if __name__ == "__main__":
    main()
