import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
from aiogram import Bot
from aiogram.types import FSInputFile
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

import db

logger = logging.getLogger(__name__)
SAMPLE_PHOTO = Path(__file__).parent / "sample_desk.jpg"


def format_op_tag(op: dict) -> str:
    if op.get("username"):
        return f"@{op['username']} ({op['full_name']})"
    if op.get("tg_id"):
        return f'<a href="tg://user?id={op["tg_id"]}">{op["full_name"]}</a>'
    return f"<b>{op['full_name']}</b>"


def format_mentions(operators: list[dict]) -> str:
    return "\n".join(f"• {format_op_tag(op)}" for op in operators)


async def send_shift_end_reminder(bot: Bot, group_id: int, operators: list[dict]) -> None:
    if not operators:
        return
    mentions = format_mentions(operators)
    caption = (
        f"⏰ <b>Ish vaqti tugashiga 5 daqiqa qoldi!</b>\n\n"
        f"{mentions}\n\n"
        f"Iltimos, o'tirgan joyingizni tartibga keltirib, <b>rasmini gruppaga tashlab keting</b> 📸"
    )
    if SAMPLE_PHOTO.exists():
        await bot.send_photo(
            chat_id=group_id,
            photo=FSInputFile(SAMPLE_PHOTO),
            caption=caption,
            parse_mode="HTML",
        )
    else:
        await bot.send_message(chat_id=group_id, text=caption, parse_mode="HTML")


async def send_daily_briefing(bot: Bot, group_id: int, operators: list[dict], day_idx: int) -> None:
    day_name = db.WEEKDAYS_UZ[day_idx]
    working_lines = []
    off_lines = []

    for op in operators:
        shift = op["schedule"].get(str(day_idx), "").strip()
        if not shift:
            continue
        if shift.lower() == "off":
            off_lines.append(f"• {format_op_tag(op)} — <b>Bugun damdasan!</b> 🌴")
        else:
            working_lines.append(f"• {format_op_tag(op)} — bugun <b>{shift}</b> da ishga kelishing kerak ⏰")

    if not working_lines and not off_lines:
        return

    parts = [f"📅 <b>Bugungi ish jadvali ({day_name})</b>\n"]
    if working_lines:
        parts.append("💼 <b>Bugun ishga chiqadiganlar:</b>\n" + "\n".join(working_lines))
    if off_lines:
        parts.append("\n🌴 <b>Bugun dam olayotganlar:</b>\n" + "\n".join(off_lines))

    await bot.send_message(chat_id=group_id, text="\n".join(parts), parse_mode="HTML")


async def send_day_off_reminder(bot: Bot, group_id: int, operators: list[dict], day_idx: int) -> None:
    await send_daily_briefing(bot, group_id, operators, day_idx)


async def send_cleaning_reminder(bot: Bot, group_id: int, operators: list[dict], day_idx: int) -> None:
    if not operators:
        return
    day_name = db.WEEKDAYS_UZ[day_idx]
    mentions = format_mentions(operators)
    text = (
        f"🧹 <b>Uborka kuni ({day_name})</b>\n\n"
        f"{mentions}\n\n"
        f"Bugun sizga uborka qilish kuni! Ish vaqtida o'z hududingizni tozalab, tartibga keltirishni unutmang!"
    )
    await bot.send_message(chat_id=group_id, text=text, parse_mode="HTML")


def _shift_ends_at(shift_val: str, target_hhmm: str, crosses_midnight_expected: bool) -> bool:
    if not shift_val or shift_val.lower() == "off" or "-" not in shift_val:
        return False
    start_s, end_s = [p.strip() for p in shift_val.split("-", 1)]
    crosses = end_s < start_s
    return crosses == crosses_midnight_expected and end_s == target_hhmm


async def check_schedules(bot: Bot, tz: ZoneInfo) -> None:
    group_id_str = db.get_setting("group_id")
    if not group_id_str:
        return

    try:
        group_id = int(group_id_str)
    except ValueError:
        logger.error("Noto'g'ri group_id: %s", group_id_str)
        return

    now = datetime.now(tz)
    now_hhmm = now.strftime("%H:%M")
    today_idx = now.weekday()
    yesterday_idx = (today_idx - 1) % 7

    operators = db.list_operators()
    if not operators:
        return

    # 1. Ish vaqti tugashiga 5 minut qolganda rasm so'rash
    # Tungi smenalar (masalan 18:00-02:00) kecha boshlangan bo'ladi, shuning uchun:
    # - kechagi smena yarim tundan o'tib bugun target_time da tugasa -> qo'shamiz
    # - bugungi smena yarim tundan o'tmay bugun target_time da tugasa -> qo'shamiz
    target_dt = now + timedelta(minutes=5)
    target_hhmm = target_dt.strftime("%H:%M")
    target_day_idx = target_dt.weekday()
    prev_of_target_idx = (target_day_idx - 1) % 7

    shift_ops = []
    for op in operators:
        sched = op["schedule"]
        yest_shift = sched.get(str(prev_of_target_idx), "")
        today_shift = sched.get(str(target_day_idx), "")
        if _shift_ends_at(yest_shift, target_hhmm, crosses_midnight_expected=True) or _shift_ends_at(
            today_shift, target_hhmm, crosses_midnight_expected=False
        ):
            shift_ops.append(op)

    if shift_ops and db.get_setting("auto_photo_enabled") == "1":
        try:
            await send_shift_end_reminder(bot, group_id, shift_ops)
        except Exception as e:
            logger.exception("Shift eslatmasini yuborishda xato: %s", e)

    # 2. Har kuni ish boshlanishidan oldin kunlik jadval (kim nechada ishga keladi + kim damda)
    day_off_time = db.get_setting("day_off_remind_time").strip()
    if now_hhmm == day_off_time:
        try:
            await send_daily_briefing(bot, group_id, operators, today_idx)
        except Exception as e:
            logger.exception("Kunlik jadval eslatmasini yuborishda xato: %s", e)

    # 3. Uborka kuni eslatmasi (har bir operatorning o'z uborka kuni bo'yicha)
    cleaning_times = {
        x.strip() for x in db.get_setting("cleaning_remind_times").split(",") if x.strip()
    }
    if now_hhmm in cleaning_times:
        # Agar soat 00:00-05:59 oralig'ida bo'lsa, kechagi tungi smenaning uborka kunini ham tekshiramiz
        check_day = yesterday_idx if now.hour < 6 else today_idx
        cleaning_ops = [op for op in operators if op["cleaning_day"] == check_day]
        if cleaning_ops:
            try:
                await send_cleaning_reminder(bot, group_id, cleaning_ops, check_day)
            except Exception as e:
                logger.exception("Uborka eslatmasini yuborishda xato: %s", e)


async def self_ping() -> None:
    url = os.getenv("RENDER_EXTERNAL_URL", "https://tg-operator-bot.onrender.com").rstrip("/") + "/health"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                logger.info("Self-ping %s -> %s", url, resp.status)
    except Exception as e:
        logger.warning("Self-ping xato: %s", e)


def setup_scheduler(bot: Bot, timezone_name: str) -> AsyncIOScheduler:
    tz = ZoneInfo(timezone_name)
    scheduler = AsyncIOScheduler(timezone=tz)
    scheduler.add_job(
        check_schedules,
        trigger=CronTrigger(second=0, timezone=tz),
        args=[bot, tz],
        id="minute_checker",
        replace_existing=True,
    )
    scheduler.add_job(
        self_ping,
        trigger=IntervalTrigger(minutes=5, timezone=tz),
        id="render_self_ping",
        replace_existing=True,
    )
    return scheduler
