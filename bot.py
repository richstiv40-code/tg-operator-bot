import asyncio
import json
import logging
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv

import db
from scheduler import (
    send_cleaning_reminder,
    send_daily_owner_report,
    send_day_off_reminder,
    send_shift_end_reminder,
    setup_scheduler,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
TIMEZONE = os.getenv("TIMEZONE", "Asia/Tashkent").strip()
ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

dp = Dispatcher()


def is_owner_user(user) -> bool:
    if not user:
        return False
    uid = user.id
    if ADMIN_IDS:
        return uid in ADMIN_IDS
    owner_id = db.get_setting("owner_id")
    if not owner_id:
        return False
    return str(uid) == owner_id


def is_owner(message: Message) -> bool:
    return is_owner_user(message.from_user)


def format_help() -> str:
    return (
        "🤖 <b>Operatorlar nazorat boti (Tungi smena)</b>\n\n"
        "<b>Asosiy buyruqlar (faqat siz uchun):</b>\n"
        "• <code>/set_group</code> — shu gruppani asosiy gruppa qilib saqlash\n"
        "• <code>/ops</code> — barcha operatorlar ro'yxati (ID, dam va uborka kunlari)\n"
        "• <code>/link_op ID @username</code> — operatorga Telegram username biriktirish\n"
        "• <code>/del_op ID</code> — operatorni o'chirish\n"
        "• <code>/uborka_vaqt 21:00,00:00</code> — uborka eslatma vaqtlarini belgilash\n"
        "• <code>/dam_vaqt 16:00</code> — dam kuni eslatma vaqtini belgilash\n"
        "• <code>/sozlamalar</code> — joriy sozlamalarni ko'rish\n\n"
        "<b>📝 Davomat va Otmetka:</b>\n"
        "• <code>/davomat</code> (yoki <code>/otmetka</code>) — operatorlarni bittalab otmetka qilish interaktiv tugmalarini chiqarish\n\n"
        "<b>Gruppaga xabar yuborish:</b>\n"
        "• <code>/yubor xabar matni</code> — bot nomidan gruppaga xabar yuborish\n"
        "• <code>/all xabar matni</code> — barcha operatorlarni otmetka qilib gruppaga yuborish\n\n"
        "<b>Test buyruqlari (gruppaga yuboradi):</b>\n"
        "• <code>/test_rasm</code> — 5 minut qolgan rasm eslatmasini gruppaga yuborish\n"
        "• <code>/test_dam</code> — bugungi dam kuni eslatmasini gruppaga yuborish\n"
        "• <code>/test_uborka</code> — bugungi uborka eslatmasini gruppaga yuborish"
    )


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📌 Buyruqlar"), KeyboardButton(text="📥 Ma'lumot kiritish")],
            [KeyboardButton(text="⚙️ Sozlamalar")],
        ],
        resize_keyboard=True,
    )


def commands_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📅 Bugungi jadval"), KeyboardButton(text="📝 Davomat (Otmetka)")],
            [KeyboardButton(text="🌴 Dam kuni"), KeyboardButton(text="🧹 Uborka eslatmasi")],
            [KeyboardButton(text="📸 Rasm eslatmasi"), KeyboardButton(text="📊 Kunlik hisobot")],
            [KeyboardButton(text="⬅️ Orqaga")],
        ],
        resize_keyboard=True,
    )


def settings_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔄 Avto rasm"), KeyboardButton(text="📋 Operatorlar")],
            [KeyboardButton(text="✏️ Tahrirlash"), KeyboardButton(text="📊 Joriy sozlamalar")],
            [KeyboardButton(text="⬅️ Orqaga")],
        ],
        resize_keyboard=True,
    )


def get_current_shift_info(tz: ZoneInfo) -> tuple[str, int]:
    now = datetime.now(tz)
    shift_dt = now - timedelta(hours=6) if now.hour < 6 else now
    return shift_dt.strftime("%Y-%m-%d"), shift_dt.weekday()


def get_attendance_data(date_str: str) -> dict:
    raw = db.get_setting(f"attend_{date_str}")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


def save_attendance_data(date_str: str, data: dict) -> None:
    db.set_setting(f"attend_{date_str}", json.dumps(data, ensure_ascii=False))


def check_user_matches_op(user, op: dict) -> bool:
    if not user:
        return False
    if op.get("tg_id") and user.id == op["tg_id"]:
        return True
    if user.username and op.get("username"):
        if user.username.lstrip("@").lower() == op["username"].lstrip("@").lower():
            if not op.get("tg_id"):
                db.auto_link_tg_user(
                    tg_id=user.id,
                    username=user.username,
                    first_name=user.first_name or "",
                    last_name=user.last_name or "",
                )
            return True
    user_fullname = f"{user.first_name or ''} {user.last_name or ''}".strip().lower()
    op_name = op.get("full_name", "").strip().lower()
    if op_name and op_name in user_fullname:
        return True
    return False


def generate_attendance_card(shift_date: str, day_idx: int) -> tuple[str, InlineKeyboardMarkup]:
    ops = db.list_operators()
    att_data = get_attendance_data(shift_date)
    day_name = db.WEEKDAYS_UZ[day_idx]

    working_ops = []
    off_ops = []
    for op in ops:
        shift = op["schedule"].get(str(day_idx), "").strip()
        if shift and shift.lower() != "off":
            working_ops.append(op)
        elif shift.lower() == "off":
            off_ops.append(op)

    target_ops = working_ops if working_ops else ops

    lines = [
        f"📋 <b>Davomat (Otmetka) — {shift_date} ({day_name})</b>",
        "👇 Operatorlar, smenaga kelganingizni tasdiqlash uchun o'z ismingiz tugmasiga bosing:\n",
    ]

    kb_rows = []
    for op in target_ops:
        op_id_str = str(op["id"])
        shift = op["schedule"].get(str(day_idx), "")
        shift_text = f" ({shift})" if shift and shift.lower() != "off" else ""

        info = att_data.get(op_id_str)
        if info and info.get("status") == "present":
            t = info.get("time", "")
            lines.append(f"✅ <b>{op['full_name']}</b>{shift_text} — Keldi ({t})")
            btn_text = f"✅ {op['full_name']} ({t})"
        else:
            lines.append(f"⏳ <b>{op['full_name']}</b>{shift_text} — Kutilmoqda")
            btn_text = f"⏳ {op['full_name']}"

        kb_rows.append(
            [InlineKeyboardButton(text=btn_text, callback_data=f"att:tg:{op['id']}:{shift_date}")]
        )

    if off_ops and working_ops:
        lines.append(f"\n🌴 <i>Dam olish kuni: {', '.join(o['full_name'] for o in off_ops)}</i>")

    control_row = [
        InlineKeyboardButton(text="🔄 Yangilash", callback_data=f"att:ref:{shift_date}"),
        InlineKeyboardButton(text="👑 Barchasi keldi", callback_data=f"att:all:{shift_date}"),
    ]
    kb_rows.append(control_row)

    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)


@dp.message(Command("start", "help"))
async def cmd_help(message: Message) -> None:
    if not message.from_user:
        return
    owner_id = db.get_setting("owner_id")
    kb = main_menu_keyboard() if message.chat.type == "private" else None
    if not owner_id and not ADMIN_IDS and message.chat.type == "private":
        db.set_setting("owner_id", str(message.from_user.id))
        await message.answer(
            f"✅ Siz botning <b>yagona egasi</b> sifatida saqlandingiz (ID: <code>{message.from_user.id}</code>).\n"
            f"Endi botdan faqat siz foydalana olasiz!\n\n" + format_help(),
            parse_mode="HTML",
            reply_markup=kb,
        )
        return
    if not is_owner(message):
        return
    await message.answer(format_help(), parse_mode="HTML", reply_markup=kb)


@dp.message(Command("set_group"))
async def cmd_set_group(message: Message) -> None:
    if not is_owner(message):
        return
    if message.chat.type not in ("group", "supergroup"):
        await message.reply("⚠️ Bu buyruqni gruppaning ichida yuboring.")
        return
    db.set_setting("group_id", str(message.chat.id))
    await message.reply(f"✅ Gruppa saqlandi! ID: <code>{message.chat.id}</code>", parse_mode="HTML")


@dp.message(Command("davomat", "otmetka"))
async def cmd_davomat(message: Message, bot: Bot) -> None:
    if message.chat.type == "private" and not is_owner(message):
        return

    tz = ZoneInfo(TIMEZONE)
    shift_date, day_idx = get_current_shift_info(tz)
    text, kb = generate_attendance_card(shift_date, day_idx)

    if message.chat.type in ("group", "supergroup"):
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
        return

    group_id_str = db.get_setting("group_id")
    if group_id_str:
        await bot.send_message(chat_id=int(group_id_str), text=text, reply_markup=kb, parse_mode="HTML")
        await message.reply("✅ Davomat kartasi guruhga yuborildi!", reply_markup=main_menu_keyboard())
    else:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith("att:"))
async def handle_attendance_callback(callback: CallbackQuery) -> None:
    parts = callback.data.split(":")
    action = parts[1]
    shift_date = parts[-1]

    tz = ZoneInfo(TIMEZONE)
    try:
        shift_dt = datetime.strptime(shift_date, "%Y-%m-%d")
        day_idx = shift_dt.weekday()
    except Exception:
        shift_date, day_idx = get_current_shift_info(tz)

    admin = is_owner_user(callback.from_user)
    att_data = get_attendance_data(shift_date)
    ops = db.list_operators()

    if action == "tg":
        op_id = int(parts[2])
        target_op = next((o for o in ops if o["id"] == op_id), None)
        if not target_op:
            await callback.answer("❌ Operator topilmadi!", show_alert=True)
            return

        is_self = check_user_matches_op(callback.from_user, target_op)

        if not admin and not is_self:
            await callback.answer(
                f"⚠️ Bu tugma faqat {target_op['full_name']} yoki bot egasi uchun!",
                show_alert=True,
            )
            return

        op_id_str = str(op_id)
        current = att_data.get(op_id_str)
        now_time = datetime.now(tz).strftime("%H:%M")

        if current and current.get("status") == "present":
            if admin:
                del att_data[op_id_str]
                save_attendance_data(shift_date, att_data)
                await callback.answer(f"⏳ {target_op['full_name']} kutilmoqda holatiga qaytarildi.")
            else:
                await callback.answer(f"✅ Siz allaqachon otmetka qilingansiz ({current.get('time')})!", show_alert=True)
                return
        else:
            att_data[op_id_str] = {
                "status": "present",
                "time": now_time,
                "by": "admin" if admin and not is_self else "self",
                "marked_by": callback.from_user.id,
            }
            save_attendance_data(shift_date, att_data)
            await callback.answer(f"✅ {target_op['full_name']} smenaga keldi deb qayd etildi! ({now_time})")

    elif action == "all":
        if not admin:
            await callback.answer("⚠️ Barchasini birdan faqat admin belgilashi mumkin!", show_alert=True)
            return
        now_time = datetime.now(tz).strftime("%H:%M")
        for op in ops:
            op_id_str = str(op["id"])
            if op_id_str not in att_data:
                att_data[op_id_str] = {
                    "status": "present",
                    "time": now_time,
                    "by": "admin",
                    "marked_by": callback.from_user.id,
                }
        save_attendance_data(shift_date, att_data)
        await callback.answer("✅ Barcha operatorlar keldi deb belgilandi!")

    elif action == "ref":
        await callback.answer("🔄 Davomat yangilandi.")

    text, kb = generate_attendance_card(shift_date, day_idx)
    try:
        if callback.message:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest:
        pass
    except Exception as e:
        logger.error("Davomat xabarini tahrirlashda xato: %s", e)


@dp.message(Command("link_op"))
async def cmd_link_op(message: Message) -> None:
    if not is_owner(message):
        return

    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit():
        await message.reply(
            "⚠️ Format: <code>/link_op ID @username</code>\n"
            "Misol: <code>/link_op 1 @adiba_op</code> (ID ni <code>/ops</code> dan ko'ring)",
            parse_mode="HTML",
        )
        return

    op_id = int(parts[1])
    name = db.link_username(op_id, parts[2])
    if name:
        await message.reply(f"✅ <b>{name}</b> ga @{parts[2].lstrip('@').lower()} biriktirildi!", parse_mode="HTML")
    else:
        await message.reply("❌ Bunday ID li operator topilmadi.")


@dp.message(Command("add_op"))
async def cmd_add_op(message: Message) -> None:
    if not is_owner(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 5:
        await message.reply(
            "⚠️ Format: <code>/add_op Ism Familiya 18:00-02:00 dam_kuni uborka_kuni</code>\n"
            "Misol: <code>/add_op Ali Valiyev 18:00-02:00 yakshanba juma</code>",
            parse_mode="HTML",
        )
        return
    uborka_idx = db.parse_weekday(parts[-1])
    dam_idx = db.parse_weekday(parts[-2])
    shift_str = parts[-3]
    full_name = " ".join(parts[1:-3])
    if "-" not in shift_str or dam_idx is None:
        await message.reply("⚠️ Smena (`18:00-02:00`) yoki dam kuni noto'g'ri.", parse_mode="HTML")
        return
    sched = {str(d): ("off" if d == dam_idx else shift_str) for d in range(7)}
    db.upsert_operator(full_name=full_name, schedule=sched, cleaning_day=uborka_idx)
    await message.reply(
        f"✅ <b>{full_name}</b> saqlandi!\n"
        f"⏰ Smena: <code>{shift_str}</code> | 🌴 Dam: <b>{db.WEEKDAYS_UZ[dam_idx]}</b> | "
        f"🧹 Uborka: <b>{db.WEEKDAYS_UZ[uborka_idx] if uborka_idx is not None else 'yoq'}</b>",
        parse_mode="HTML",
    )


@dp.message(Command("set_dam"))
async def cmd_set_dam(message: Message) -> None:
    if not is_owner(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit():
        await message.reply("⚠️ Format: <code>/set_dam ID shanba</code>", parse_mode="HTML")
        return
    day_idx = db.parse_weekday(parts[2])
    if day_idx is None:
        await message.reply("⚠️ Hafta kuni noto'g'ri (masalan: <code>dushanba</code>, <code>shanba</code>).", parse_mode="HTML")
        return
    name = db.update_operator_day_off(int(parts[1]), day_idx)
    if name:
        await message.reply(f"✅ <b>{name}</b> ning dam kuni <b>{db.WEEKDAYS_UZ[day_idx]}</b> ga o'zgartirildi!", parse_mode="HTML")
    else:
        await message.reply("❌ Bunday ID li operator topilmadi.")


@dp.message(Command("set_smena"))
async def cmd_set_smena(message: Message) -> None:
    if not is_owner(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit() or "-" not in parts[2]:
        await message.reply("⚠️ Format: <code>/set_smena ID 18:00-02:00</code>", parse_mode="HTML")
        return
    name = db.update_operator_shift(int(parts[1]), parts[2])
    if name:
        await message.reply(f"✅ <b>{name}</b> ning smenasi <code>{parts[2]}</code> ga o'zgartirildi!", parse_mode="HTML")
    else:
        await message.reply("❌ Bunday ID li operator topilmadi.")


@dp.message(Command("set_uborka"))
async def cmd_set_uborka(message: Message) -> None:
    if not is_owner(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit():
        await message.reply("⚠️ Format: <code>/set_uborka ID juma</code> (yoki <code>yoq</code>)", parse_mode="HTML")
        return
    day_idx = None if parts[2].lower() in ("yoq", "yo'q", "none") else db.parse_weekday(parts[2])
    if parts[2].lower() not in ("yoq", "yo'q", "none") and day_idx is None:
        await message.reply("⚠️ Hafta kuni noto'g'ri.", parse_mode="HTML")
        return
    name = db.update_operator_cleaning(int(parts[1]), day_idx)
    if name:
        label = db.WEEKDAYS_UZ[day_idx] if day_idx is not None else "yo'q"
        await message.reply(f"✅ <b>{name}</b> ning uborka kuni <b>{label}</b> ga o'zgartirildi!", parse_mode="HTML")
    else:
        await message.reply("❌ Bunday ID li operator topilmadi.")


@dp.message(Command("del_op"))
async def cmd_del_op(message: Message) -> None:
    if not is_owner(message):
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.reply("⚠️ Format: <code>/del_op ID</code>", parse_mode="HTML")
        return

    name = db.delete_operator_by_id(int(parts[1]))
    if name:
        await message.reply(f"🗑 <b>{name}</b> o'chirildi.", parse_mode="HTML")
    else:
        await message.reply("❌ Bunday ID li operator topilmadi.")


@dp.message(Command("ops"))
async def cmd_ops(message: Message) -> None:
    if not is_owner(message):
        return
    ops = db.list_operators()
    if not ops:
        await message.reply("📋 Hozircha operatorlar ro'yxati bo'sh.")
        return

    lines = ["📋 <b>Operatorlar ro'yxati:</b>\n"]
    for op in ops:
        tag = f"@{op['username']}" if op["username"] else "<i>username yo'q</i>"
        uborka = db.WEEKDAYS_UZ[op["cleaning_day"]] if op["cleaning_day"] is not None else "yo'q"
        off_days = [
            db.WEEKDAYS_UZ[int(d)] for d, v in op["schedule"].items() if v.lower() == "off"
        ]
        dam = ", ".join(off_days) if off_days else "yo'q"
        shifts = sorted({v for v in op["schedule"].values() if v.lower() != "off"})
        smena = ", ".join(shifts) if shifts else "kiritilmagan"
        lines.append(
            f"<b>{op['id']}. {op['full_name']}</b> ({tag})\n"
            f"   ⏰ {smena} | 🌴 Dam: {dam} | 🧹 Uborka: {uborka}"
        )
    await message.reply("\n".join(lines), parse_mode="HTML")


@dp.message(Command("uborka_vaqt"))
async def cmd_uborka_vaqt(message: Message) -> None:
    if not is_owner(message):
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.reply("⚠️ Format: <code>/uborka_vaqt 21:00,00:00</code>", parse_mode="HTML")
        return

    times = [t.strip() for t in parts[1].split(",") if t.strip()]
    if not times or not all(TIME_RE.match(t) for t in times):
        await message.reply("⚠️ Vaqtlar <code>HH:MM</code> formatida bo'lsin (masalan: <code>21:00,00:00</code>).", parse_mode="HTML")
        return

    db.set_setting("cleaning_remind_times", ",".join(times))
    await message.reply(f"✅ Uborka eslatma vaqtlari saqlandi: <code>{', '.join(times)}</code>", parse_mode="HTML")


@dp.message(Command("dam_vaqt"))
async def cmd_dam_vaqt(message: Message) -> None:
    if not is_owner(message):
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not TIME_RE.match(parts[1]):
        await message.reply("⚠️ Format: <code>/dam_vaqt 16:00</code>", parse_mode="HTML")
        return

    db.set_setting("day_off_remind_time", parts[1])
    await message.reply(f"✅ Dam kuni eslatma vaqti saqlandi: <b>{parts[1]}</b>", parse_mode="HTML")


@dp.message(Command("sozlamalar"))
async def cmd_settings(message: Message) -> None:
    if not is_owner(message):
        return
    group_id = db.get_setting("group_id") or "belgilanmagan (/set_group)"
    dam_vaqt = db.get_setting("day_off_remind_time")
    cleaning_times = db.get_setting("cleaning_remind_times")
    auto_photo = "✅ YOQILGAN" if db.get_setting("auto_photo_enabled") == "1" else "⏸ O'CHIRILGAN"

    await message.reply(
        f"⚙️ <b>Sozlamalar:</b>\n\n"
        f"• Gruppa ID: <code>{group_id}</code>\n"
        f"• Vaqt mintaqasi: <code>{TIMEZONE}</code>\n"
        f"• Avto rasm (5 min oldin): <b>{auto_photo}</b>\n"
        f"• Kunlik jadval/dam vaqti: <b>{dam_vaqt}</b>\n"
        f"• Uborka eslatma vaqtlari: <code>{cleaning_times}</code>\n\n"
        f"<b>O'zgartirish uchun:</b>\n"
        f"• <code>/dam_vaqt 15:00</code>\n"
        f"• <code>/uborka_vaqt 21:00,00:00</code>\n"
        f"• <code>/link_op ID @username</code>\n"
        f"• <code>/davomat</code> (otmetka qilish)\n"
        f"• Gruppada <code>/set_group</code>",
        parse_mode="HTML",
        reply_markup=main_menu_keyboard() if message.chat.type == "private" else None,
    )


@dp.message(Command("yubor", "all"))
async def cmd_send_to_group(message: Message, bot: Bot) -> None:
    if not is_owner(message):
        return

    group_id_str = db.get_setting("group_id")
    if not group_id_str:
        await message.reply("⚠️ Avval gruppada <code>/set_group</code> deb yozib gruppani saqlang.", parse_mode="HTML")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.reply("⚠️ Format: <code>/yubor xabar matni</code> yoki <code>/all xabar matni</code>", parse_mode="HTML")
        return

    cmd = parts[0].lstrip("/").split("@")[0]
    text = parts[1]
    if cmd == "all":
        from scheduler import format_mentions
        ops = db.list_operators()
        mentions = format_mentions(ops) if ops else ""
        text = f"{text}\n\n{mentions}" if mentions else text

    await bot.send_message(chat_id=int(group_id_str), text=text, parse_mode="HTML")
    if message.chat.type == "private":
        await message.reply("✅ Gruppaga yuborildi!")


@dp.message(Command("test_rasm", "test_dam", "test_uborka"))
async def cmd_test(message: Message, bot: Bot) -> None:
    if not is_owner(message):
        return

    ops = db.list_operators()
    if not ops:
        await message.reply("⚠️ Operatorlar ro'yxati bo'sh.")
        return

    group_id_str = db.get_setting("group_id")
    target_chat_id = int(group_id_str) if group_id_str else message.chat.id

    tz = ZoneInfo(TIMEZONE)
    now = datetime.now(tz)
    today_idx = now.weekday()
    cmd = (message.text or "").split()[0].lstrip("/").split("@")[0]

    if cmd == "test_rasm":
        await send_shift_end_reminder(bot, target_chat_id, ops[:3])
    elif cmd == "test_dam":
        today_off = [op for op in ops if op["schedule"].get(str(today_idx), "").lower() == "off"]
        await send_day_off_reminder(bot, target_chat_id, today_off or ops[:2], today_idx)
    elif cmd == "test_uborka":
        today_clean = [op for op in ops if op["cleaning_day"] == today_idx]
        await send_cleaning_reminder(bot, target_chat_id, today_clean or ops[:2], today_idx)

    if message.chat.type == "private" and group_id_str:
        await message.reply("✅ Gruppaga yuborildi!")


def _find_mentioned_operators(text: str, ops: list[dict]) -> list[dict]:
    low = text.lower()
    if any(k in low for k in ("hammaga", "barchaga", "bollar", "operatorlar", "все", "всем")):
        return ops
    matched = []
    for op in ops:
        name_parts = [p.lower() for p in op["full_name"].split() if len(p) >= 3]
        if any(part in low for part in name_parts):
            matched.append(op)
    return matched


@dp.message(F.chat.type == "private", F.text.in_({
    "📌 Buyruqlar",
    "⚙️ Sozlamalar",
    "⬅️ Orqaga",
    "📅 Bugungi jadval",
    "📝 Davomat (Otmetka)",
    "🌴 Dam kuni",
    "🧹 Uborka eslatmasi",
    "📸 Rasm eslatmasi",
    "📊 Kunlik hisobot",
    "🔄 Avto rasm",
    "📋 Operatorlar",
    "✏️ Tahrirlash",
    "📊 Joriy sozlamalar",
}))
async def handle_menu_buttons(message: Message, bot: Bot) -> None:
    if not is_owner(message):
        return

    btn = message.text
    if btn == "📌 Buyruqlar":
        await message.answer("📌 <b>Buyruqlar bo'limi:</b>", parse_mode="HTML", reply_markup=commands_menu_keyboard())
        return
    if btn == "⚙️ Sozlamalar":
        await message.answer("⚙️ <b>Sozlamalar bo'limi:</b>", parse_mode="HTML", reply_markup=settings_menu_keyboard())
        return
    if btn == "⬅️ Orqaga":
        await message.answer("🏠 <b>Asosiy menyu:</b>", parse_mode="HTML", reply_markup=main_menu_keyboard())
        return
    if btn == "📊 Kunlik hisobot":
        await send_daily_owner_report(bot, message.chat.id, ZoneInfo(TIMEZONE))
        return
    if btn == "📝 Davomat (Otmetka)":
        await cmd_davomat(message, bot)
        return
    if btn == "✏️ Tahrirlash":
        await message.reply(
            "✏️ <b>Jadvalni tahrirlash buyruqlari:</b>\n\n"
            "• Yangi operator: <code>/add_op Ali Valiyev 18:00-02:00 yakshanba juma</code>\n"
            "• Smenani o'zgartirish: <code>/set_smena ID 19:00-03:00</code>\n"
            "• Dam kunini o'zgartirish: <code>/set_dam ID shanba</code>\n"
            "• Uborka kunini o'zgartirish: <code>/set_uborka ID chorshanba</code>\n"
            "• Username ulash: <code>/link_op ID @username</code>\n"
            "• O'chirish: <code>/del_op ID</code>\n\n"
            "<i>(Operator ID sini <code>📋 Operatorlar</code> tugmasidan ko'rasiz)</i>",
            parse_mode="HTML",
            reply_markup=settings_menu_keyboard(),
        )
        return
    if btn == "🔄 Avto rasm":
        cur = db.get_setting("auto_photo_enabled") == "1"
        new_val = "0" if cur else "1"
        db.set_setting("auto_photo_enabled", new_val)
        status = "✅ <b>YOQILDI</b> (ish tugashidan 5 minut oldin avto rasm eslatadi)" if new_val == "1" else "⏸ <b>O'CHIRILDI</b>"
        await message.reply(f"🔄 Avto rasm eslatmasi: {status}", parse_mode="HTML", reply_markup=settings_menu_keyboard())
        return
    if btn == "📋 Operatorlar":
        await cmd_ops(message)
        return
    if btn == "📊 Joriy sozlamalar":
        await cmd_settings(message)
        return

    ops = db.list_operators()
    if not ops:
        await message.reply("⚠️ Operatorlar ro'yxati bo'sh.")
        return

    group_id_str = db.get_setting("group_id")
    target_chat_id = int(group_id_str) if group_id_str else message.chat.id
    tz = ZoneInfo(TIMEZONE)
    today_idx = datetime.now(tz).weekday()

    if btn == "📅 Bugungi jadval":
        await send_day_off_reminder(bot, target_chat_id, ops, today_idx)
    elif btn == "🌴 Dam kuni":
        from scheduler import format_mentions
        today_off = [op for op in ops if op["schedule"].get(str(today_idx), "").lower() == "off"]
        if not today_off:
            await message.reply("ℹ️ Bugun dam olish kunidagi operator yo'q.", reply_markup=main_menu_keyboard())
            return
        day_name = db.WEEKDAYS_UZ[today_idx]
        text = (
            f"🌴 <b>Dam olish kuni ({day_name})</b>\n\n"
            f"{format_mentions(today_off)}\n\n"
            f"Bugun sizlarga dam olish kuni! Yaxshi dam oling 😊"
        )
        await bot.send_message(chat_id=target_chat_id, text=text, parse_mode="HTML")
    elif btn == "🧹 Uborka eslatmasi":
        today_clean = [op for op in ops if op["cleaning_day"] == today_idx]
        if not today_clean:
            await message.reply("ℹ️ Bugun uborka kuni belgilangan operator yo'q.", reply_markup=main_menu_keyboard())
            return
        await send_cleaning_reminder(bot, target_chat_id, today_clean, today_idx)
    elif btn == "📸 Rasm eslatmasi":
        working_today = [
            op for op in ops
            if op["schedule"].get(str(today_idx), "") and op["schedule"].get(str(today_idx), "").lower() != "off"
        ]
        await send_shift_end_reminder(bot, target_chat_id, working_today or ops[:3])

    if group_id_str:
        await message.reply("✅ Gruppaga yuborildi!", reply_markup=main_menu_keyboard())


@dp.message(F.chat.type == "private", F.text == "📥 Ma'lumot kiritish")
async def start_batch_input(message: Message) -> None:
    if not is_owner(message):
        return
    db.get_setting(f"batch_{message.from_user.id}") # safe read
    db.set_setting(f"batch_{message.from_user.id}", json.dumps([]))
    kb = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🏁 Tugatish va yuborish"), KeyboardButton(text="❌ Bekor qilish")],
            [KeyboardButton(text="⬅️ Orqaga")],
        ],
        resize_keyboard=True,
    )
    await message.reply(
        "📝 <b>Ma'lumotlarni bittalab kiritish rejimi boshlandi.</b>\n\n"
        "Endi botga ma'lumotlarni bittalab yuboravering. Hammasini kiritib bo'lgach, "
        "<b>\"🏁 Tugatish va yuborish\"</b> tugmasini bosing.",
        parse_mode="HTML",
        reply_markup=kb,
    )


@dp.message(F.chat.type == "private", F.text == "❌ Bekor qilish")
async def cancel_batch_input(message: Message) -> None:
    if not is_owner(message):
        return
    db.set_setting(f"batch_{message.from_user.id}", "")
    await message.reply("❌ Ma'lumot kiritish bekor qilindi.", reply_markup=main_menu_keyboard())


@dp.message(F.chat.type == "private", F.text == "🏁 Tugatish va yuborish")
async def finish_batch_input(message: Message, bot: Bot) -> None:
    if not is_owner(message):
        return
    raw = db.get_setting(f"batch_{message.from_user.id}")
    db.set_setting(f"batch_{message.from_user.id}", "")

    items = []
    try:
        if raw:
            items = json.loads(raw)
    except Exception:
        pass

    if not items:
        await message.reply("⚠️ Hozircha hech qanday ma'lumot kiritilmadi.", reply_markup=main_menu_keyboard())
        return

    group_id_str = db.get_setting("group_id")
    if not group_id_str:
        await message.reply("⚠️ Avval gruppada <code>/set_group</code> deb yozib gruppani saqlang.", parse_mode="HTML", reply_markup=main_menu_keyboard())
        return

    group_id = int(group_id_str)
    ops = db.list_operators()
    from scheduler import format_mentions

    combined_text = "\n".join(items)
    matched = _find_mentioned_operators(combined_text, ops)
    final_text = f"{combined_text}\n\n{format_mentions(matched)}" if matched else combined_text

    await bot.send_message(chat_id=group_id, text=final_text, parse_mode="HTML")
    await message.reply(f"✅ Kiritilgan {len(items)} ta ma'lumot va {len(matched)} ta otmetka gruppaga yuborildi!", reply_markup=main_menu_keyboard())


@dp.message(F.chat.type == "private")
async def handle_owner_free_message(message: Message, bot: Bot) -> None:
    if not is_owner(message):
        return
    if message.text and message.text.startswith("/"):
        return

    raw_batch = db.get_setting(f"batch_{message.from_user.id}")
    if raw_batch != "":
        try:
            items = json.loads(raw_batch) if raw_batch else []
        except Exception:
            items = []
        
        text_to_add = message.caption or message.text or ""
        if text_to_add:
            items.append(text_to_add)
            db.set_setting(f"batch_{message.from_user.id}", json.dumps(items, ensure_ascii=False))
            await message.reply(f"✅ Ma'lumot qo'shildi (Jami: {len(items)} ta). Davom eting yoki \"🏁 Tugatish va yuborish\" ni bosing.")
            return

    group_id_str = db.get_setting("group_id")
    if not group_id_str:
        await message.reply("⚠️ Avval gruppada <code>/set_group</code> deb yozib gruppani saqlang.", parse_mode="HTML")
        return

    group_id = int(group_id_str)
    ops = db.list_operators()
    from scheduler import format_mentions

    if message.photo:
        caption = message.caption or ""
        matched = _find_mentioned_operators(caption, ops) if caption else []
        final_caption = f"{caption}\n\n{format_mentions(matched)}" if matched else caption
        await bot.send_photo(
            chat_id=group_id,
            photo=message.photo[-1].file_id,
            caption=final_caption or None,
            parse_mode="HTML",
        )
        await message.reply("✅ Rasm gruppaga yuborildi!")
    elif message.text:
        matched = _find_mentioned_operators(message.text, ops)
        final_text = f"{message.text}\n\n{format_mentions(matched)}" if matched else message.text
        await bot.send_message(chat_id=group_id, text=final_text, parse_mode="HTML")
        if matched:
            await message.reply(f"✅ {len(matched)} ta operator otmetka qilinib gruppaga yuborildi!")
        else:
            await message.reply("✅ Xabar gruppaga yuborildi!")


@dp.message(F.chat.type.in_({"group", "supergroup"}))
async def silent_group_auto_learn(message: Message) -> None:
    if message.from_user and not message.from_user.is_bot:
        op_id = db.auto_link_tg_user(
            tg_id=message.from_user.id,
            username=message.from_user.username or "",
            first_name=message.from_user.first_name or "",
            last_name=message.from_user.last_name or "",
        )
        if message.from_user.username:
            db.update_operator_username_by_tg(message.from_user.id, message.from_user.username)
        if op_id and message.photo:
            tz = ZoneInfo(TIMEZONE)
            shift_date, _ = get_current_shift_info(tz)
            db.mark_photo_submitted(op_id, shift_date, datetime.now(tz).isoformat())


async def start_health_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", lambda _req: web.Response(text="OK"))
    app.router.add_get("/health", lambda _req: web.Response(text="OK"))
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Health server listening on port %s", port)
    return runner


async def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        raise RuntimeError("BOT_TOKEN .env faylida ko'rsatilmagan!")

    db.init_db()
    if not db.list_operators():
        import seed_data
        seed_data.main()

    health_runner = await start_health_server()
    bot = Bot(token=BOT_TOKEN)
    scheduler = setup_scheduler(bot, TIMEZONE)
    scheduler.start()
    logger.info("Bot ishga tushdi! Timezone: %s", TIMEZONE)

    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()
        await health_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())