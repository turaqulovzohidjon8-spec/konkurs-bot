# Avtomatik Reaksiyalar Bot (`@ReaksiyalarBot` uslubida)

Telegram kanallari va guruhlaridagi yangi postlarga avtomatik emoji reaksiyalar bosuvchi bot.
Hech qanday tashqi kutubxona talab qilmaydi — faqat **Python 3** standart kutubxonasi bilan ishlaydi.

## Imkoniyatlari

- Kanal va guruhlarni avtomatik ulash (bot admin qilib qoʻshilganda) yoki `@username` / forward orqali qoʻlda ulash.
- Har bir kanal/guruh uchun alohida sozlamalar:
  - Yoqish / oʻchirish
  - Tayyor emoji toʻplamlari (Ommabop, Pozitiv, Qiziqarli, Yangiliklar, Faqat like, Faqat yurak) yoki **oʻz emojilarini kiritish**
  - Rejim: **Tasodifiy** yoki **Navbatma-navbat**
  - Ehtimollik (`100%`, `75%`, `50%`, `30%`)
  - Katta reaksiya animatsiyasi (`is_big`)
  - Albom (`media_group_id`) xabarlariga takrorlanmasdan bitta reaksiya bosish
- **Koʻp reaksiya qoʻllab-quvvatlash:** Telegram Bot API chekloviga koʻra bitta bot token bitta postga **1 ta** oddiy reaksiya bosa oladi. Agar bitta postga bir nechta (masalan, 3–5 ta) har xil reaksiya kerak boʻlsa, `.env` dagi `EXTRA_BOT_TOKENS` ga qoʻshimcha bot tokenlarini yozing (har bir bot kanalga admin boʻlishi kerak).
- Bepul foydalanuvchilar uchun ixtiyoriy `/start` faollik muddati (`FREE_ACTIVE_DAYS`, `0` qilinsa cheklov oʻchadi) va kanallar limiti (`FREE_MAX_CHATS`).
- Ixtiyoriy majburiy obuna kanali (`REQUIRED_CHANNEL`).
- Admin panel (`/admin`): statistika, ommaviy xabar yuborish (broadcast), VIP berish/olib tashlash, majburiy kanalni sozlash.
- **Kanal / guruh ichidagi `/` komandalar** (buyruq posti avtomatik oʻchiriladi):
  - `/konkurs` — 1 gʻoliblik konkurs boshlash
  - `/konkurs iPhone 15` — sovrin nomi bilan konkurs
  - `/konkurs 3 | 100 000 soʻm` — 3 ta gʻoliblik konkurs
  - `/yakunlash` — konkursni yakunlab tasodifiy gʻolib(lar)ni eʼlon qilish
  - `/bekor` — faol konkursni bekor qilish
  - `/ishtirokchilar` — qatnashchilar soni
  - `/reaksiya 🔥 ❤ 👍` — kanal emojilarini almashtirish
  - `/rejim`, `/katta`, `/yoqish`, `/ochirish`, `/holat`, `/komandalar`

## Ishga tushirish

1. `.env.example` faylini `.env` nomi bilan nusxalang:
   - PowerShell:
     ```powershell
     Copy-Item .env.example .env
     ```
   - Git Bash:
     ```bash
     cp .env.example .env
     ```
2. `.env` faylini ochib, kamida quyidagilarni toʻldiring:
   - `BOT_TOKEN` — `@BotFather` dan olingan token
   - `ADMIN_IDS` — oʻzingizning Telegram ID raqamingiz (masalan, `@userinfobot` orqali bilasiz)
3. Botni ishga tushiring:
   ```bash
   python main.py
   ```

## Render ga joylash (`.env` shart emas)

Loyiha **Render Free Web Service** uchun tayyorlangan ([render.yaml](render.yaml), [requirements.txt](requirements.txt)).
Render `PORT` oʻzgaruvchisini berganda `main.py` avtomatik ravishda yengil HTTP health-check serverini (`0.0.0.0:$PORT`) ham ishga tushiradi.

1. Loyihani GitHub repozitoriyasiga yuklang (`.env` va `bot.db` ni yuklamang — `.gitignore` buni toʻsadi).
2. [Render](https://render.com) → **New** → **Blueprint** (yoki **Web Service**) tanlab GitHub repozitoriyasini ulang.
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `python main.py`
3. **Environment** boʻlimiga quyidagi oʻzgaruvchilarni qoʻshing:
   - `BOT_TOKEN` — `@BotFather` dan olingan token (kod ichiga yozmang!)
   - `ADMIN_IDS` — oʻzingizning Telegram ID raqamingiz
   - `EXTRA_BOT_TOKENS` — ixtiyoriy qoʻshimcha reaksiya bot tokenlari
4. **Deploy** bosing.

> **Render Free eslatmasi:** Bepul rejada disk vaqtinchalik (ephemeral) boʻladi — servis qayta deploy/restart boʻlganda `bot.db` yangilanishi mumkin. Doimiy saqlash kerak boʻlsa pullik **Persistent Disk** ulang yoki PostgreSQL ga oʻtkazing.

## Fayllar tuzilishi

- `main.py` — asosiy ishga tushirish fayli (long polling, Render health-check server va signal boshqaruvi)
- `render.yaml` — Render Blueprint konfiguratsiyasi
- `requirements.txt` — Render Python buildpack uchun (tashqi paket talab qilinmaydi)
- `config.py` — `.env` yuklovchi, sozlamalar va emoji toʻplamlari
- `database.py` — SQLite maʼlumotlar bazasi (foydalanuvchilar, kanallar, statistika)
- `telegram_api.py` — Telegram Bot API klienti (retry va rate-limit bilan)
- `handlers.py` — buyruqlar, tugmalar, kanal postlari, admin panel va reaksiya logikasi
- `test_bot.py` — asosiy funksiyalar uchun avtomatik testlar

## Testlarni ishga tushirish

```powershell
python -m unittest test_bot.py -v
```
