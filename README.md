# Telegram Operatorlar Nazorat Boti

Gruppadagi operatorlarni otmetka (`@username`) qilib:
1. **Dam kunlarini** oldindan eslatib turadi.
2. Har kuni **ish vaqti tugashiga 5 minut qolganda** o'tirgan joyini tartibga keltirib, rasmini tashlashni so'raydi (dam kunidagi operatorlarni bezovta qilmaydi).
3. **Uborka kuni** kelganda ish vaqtida belgilangan soatlarda eslatma yuboradi.

## Ishga tushirish

1. Telegramda `@BotFather` orqali yangi bot yarating va token oling.
2. `.env.example` faylidan nusxa olib `.env` yarating va `BOT_TOKEN` ni yozing.
3. Kutubxonalarni o'rnating:
   ```powershell
   pip install -r requirements.txt
   ```
4. Botni ishga tushiring:
   ```powershell
   python bot.py
   ```
5. Botni gruppaga qo'shing (admin qiling) va gruppada `/set_group` deb yozing.
6. Operatorlarni qo'shing:
   ```text
   /add_op @ali_op Ali 18:00 chorshanba
   /add_op @vali_op Vali 20:00 yakshanba
   ```
