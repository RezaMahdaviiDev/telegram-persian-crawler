# خزنده کانال‌های فارسی تلگرام (Persian Telegram Channel Crawler)

ابزاری ناهمگام (Async) برای جمع‌آوری، کشف گراف ارتباطی و دسته‌بندی کانال‌های عمومی فارسی تلگرام از طریق صفحات پیش‌نمایش وب (`https://t.me/s/<username>`).

## ساختار پروژه

```text
.
├── main.py                        # نقطه ورود اجرای خزنده
├── dashboard.py                   # نقطه ورود اجرای داشبورد وب
├── bot.py                         # نقطه ورود اجرای ربات تلگرام
├── .env.example                   # نمونه تنظیمات محرمانه ربات
├── seeds.txt                      # فهرست اولیه کانال‌های فارسی (Seed)
├── requirements.txt               # وابستگی‌های پایتون
├── telegram_crawler/
│   ├── __init__.py                # صادرات عمومی پکیج
│   ├── models.py                  # مدل‌های داده و نرمال‌سازی نام کاربری
│   ├── config.py                  # تنظیمات، خواندن seedها و آرگومان‌های CLI
│   ├── storage.py                 # صف و ذخیره‌سازی SQLite + خروجی JSONL
│   ├── persian.py                 # تشخیص زبان فارسی در عنوان، توضیحات و پست‌ها
│   ├── parser.py                  # استخراج اطلاعات کانال و کشف لینک‌های جدید
│   ├── seed_finder.py             # تایید زنده seedهای فارسی و تولید seeds.txt
│   ├── fetcher.py                 # دریافت ناهمگام صفحات با کنترل نرخ تطبیقی و پروکسی
│   ├── engine.py                  # موتور خزنده اولویت‌دار، صفحه‌بندی عمیق و حالت --watch
│   ├── cli.py                     # رابط خط فرمان و مدیریت سیگنال توقف
│   ├── dashboard.py               # داشبورد وب فارسی (Flask + API)
│   └── bot.py                     # ربات تلگرام برای کنترل و پایش خزنده
└── tests/
    ├── test_storage.py
    ├── test_parser_persian.py
    ├── test_fetcher_engine.py
    ├── test_dashboard.py
    └── test_bot.py
```

## نصب پیش‌نیازها

پایتون ۳.۱۲ یا بالاتر پیشنهاد می‌شود:

```bash
pip install -r requirements.txt
```

## اجرای برنامه

اجرای خزنده با تنظیمات پیش‌فرض:

```bash
python3 main.py
```

نمونه اجرا با مقیاس بالا و پایش مداوم:

```bash
python3 main.py --workers 8 --history-pages 2 --max-hub-pages 15 --watch --idle-sleep 30
```

## به‌روزرسانی و تایید خودکار Seedها (`seed_finder.py`)

برای بررسی زنده فهرست Seedهای پیشنهادی (بررسی دسترسی‌پذیری `/s/<username>` و فارسی بودن محتوا) و تولید خودکار فایل `seeds.txt` می‌توانید ماژول `seed_finder.py` را اجرا کنید:

```bash
python3 -m telegram_crawler.seed_finder
```

## گزینه‌های پیکربندی

- `seeds.txt`: فایل کانال‌های اولیه (هر نام کاربری در یک خط؛ خطوط خالی و `#` نادیده گرفته می‌شوند).
- `--seed`: افزودن کانال اولیه اضافی از خط فرمان (قابل تکرار، مثلاً `--seed zoomit --seed digiato`).
- `--workers`: تعداد کارگرهای هم‌زمان برای دریافت صفحات (پیش‌فرض: `3`؛ برای خزش پرحجم مقادیر `6` تا `12` پیشنهاد می‌شود).
- `--min-delay` و `--max-delay`: بازه تاخیر تصادفی بین درخواست‌ها بر حسب ثانیه برای جلوگیری از محدودیت نرخ (پیش‌فرض: `1.5` تا `4.0` ثانیه).
- `--history-pages`: حداکثر تعداد صفحات تاریخچه (`?before=`) برای کانال‌های عادی (پیش‌فرض: `2`).
- `--max-hub-pages`: حداکثر تعداد صفحات تاریخچه برای کانال‌های هاب پرکشف یا پرمخاطب (پیش‌فرض: `15`).
- `--hub-min-discovered` و `--hub-recrawl-hours`: حداقل تعداد کشف برای شناسایی هاب (پیش‌فرض: `3`) و بازه زمانی خزش مجدد هاب‌ها بر حسب ساعت (پیش‌فرض: `12.0`).
- `--watch`: اجرای پیوسته خزنده؛ پس از خالی شدن صف، فایل `seeds.txt` را دوباره بارگذاری کرده و هاب‌های سررسیدشده را برای کشف کانال‌های جدید دوباره بررسی می‌کند.
- `--idle-sleep`: مدت انتظار (ثانیه) بین چرخه‌های بررسی صف در حالت `--watch` (پیش‌فرض: `30.0`).
- `--proxy-file`: مسیر فایل فهرست پروکسی‌ها (هر خط یک URL پروکسی، خطوط `#` نادیده گرفته می‌شوند) برای چرخش پروکسی بین درخواست‌ها.
- `--no-adaptive-delay`: غیرفعال کردن کنترل تاخیر تطبیقی (AIMD) هنگام دریافت کد `429`.
- `--max-channels`: حداکثر تعداد کانال‌هایی که در این اجرا بررسی می‌شوند.
- `--non-persian-output`: مسیر فایل JSONL جداگانه برای ذخیره کانال‌های غیرفارسی (در کنار فایل اصلی).
- `--retry-errors`: قرار دادن دوباره کانال‌هایی که در اجراهای قبلی با خطا (`error`) مواجه شده‌اند در صف بررسی.
- `--discover-from-non-persian`: ادامه کشف کانال‌های جدید از لینک‌های موجود در کانال‌های غیرفارسی.
- `--db` و `--output`: مسیر پایگاه‌داده SQLite (پیش‌فرض `crawler.db`) و فایل خروجی JSONL (پیش‌فرض `channels_output.jsonl`).

## کشف عمیق، صف اولویت‌دار و خزش مجدد هاب‌ها (Hub Recrawling)

خزنده به صورت هوشمند کانال‌های `pending` را بر اساس اولویت (`priority` و `mention_count`) پردازش می‌کند تا کانال‌های معتبر و پُرذکر سریع‌تر بررسی شوند و شناسه‌های تبلیغاتی/بات به انتهای صف بروند. کانال‌هایی که لینک‌های متعددی به سایر کانال‌ها دارند یا مشترکین بالایی دارند به عنوان **Hub** شناخته شده و تا `--max-hub-pages` صفحه به عقب پیمایش می‌شوند (با توقف زودهنگام در صورت نبود کشف جدید). در حالت `--watch`، هاب‌ها به صورت دوره‌ای (`--hub-recrawl-hours`) دوباره بررسی می‌شوند تا کانال‌های تازه‌معرفی‌شده نیز کشف شوند.

## قابلیت ادامه از محل توقف (Resumability)

تمامی وضعیت‌های صف و نتایج (`pending`, `completed`, `non_persian`, `invalid`, `error`) در پایگاه‌داده `crawler.db` ذخیره می‌شوند و نتایج استخراج‌شده بلافاصله به صورت خط‌به‌خط در `channels_output.jsonl` ثبت و flush می‌گردند. در صورت توقف برنامه (از جمله با `Ctrl+C`)، اجرای مجدد `python3 main.py` بدون پردازش تکراری کانال‌های قبلی، خزش را از ادامه صف دنبال می‌کند و با گزینه `--retry-errors` می‌توان خطاهای قبلی را نیز دوباره بررسی کرد.

## اجرای تست‌ها

```bash
pytest -v
```

## داشبورد وب (Web Dashboard)

برای مشاهده زنده وضعیت صف، آمار کانال‌های فارسی/غیرفارسی، جستجو، افزودن سریع کانال اولیه (`Seed`)، بازنشانی خطاها، مشاهده لاگ‌ها و دانلود خروجی `JSONL` می‌توانید داشبورد وب را اجرا کنید:

```bash
python3 dashboard.py --db crawler.db --log-file crawler.log --host 127.0.0.1 --port 8080
```

سپس در مرورگر آدرس `http://127.0.0.1:8080` را باز کنید.

مسیرهای API داشبورد:
- `GET /`: رابط وب فارسی (RTL) با به‌روزرسانی خودکار، وضعیت زنده خزنده و سرعت خزش
- `GET /api/stats`: آمار وضعیت کانال‌ها، سرعت (`channels_per_min`, `channels_per_hour`)، تعداد هاب‌ها (`hubs_count`) و وضعیت فعال بودن خزنده (`crawler_active`)
- `GET /api/channels`: فهرست صفحه‌بندی‌شده با فیلتر وضعیت، جستجو، تاییدشده و مرتب‌سازی (`sort=recent|subscribers|hubs`)
- `GET /api/hubs`: فهرست برترین هاب‌های فارسی (`limit` بین `1` تا `100`)
- `GET /api/logs`: نمایش آخرین خط‌های فایل لاگ
- `POST /api/seeds`: افزودن کانال‌های جدید به صف `pending`
- `POST /api/requeue-errors`: بازگرداندن کانال‌های `error` به صف `pending`
- `GET /api/export/jsonl`: دریافت خروجی `JSONL`

## ربات تلگرام (Telegram Bot)

برای کنترل و پایش خزنده از طریق تلگرام، ابتدا فایل `.env` را بر اساس `.env.example` تنظیم کنید:

```dotenv
TELEGRAM_BOT_TOKEN=your_bot_token_here
# اختیاری: شناسه‌های عددی کاربران مجاز با کاما جدا شوند
TELEGRAM_ADMIN_IDS=123456789
```

سپس ربات را اجرا کنید:

```bash
python3 bot.py --db crawler.db --log-file crawler.log
```

دستورات ربات:
- `/start` و `/help`: نمایش راهنما و دکمه‌های شیشه‌ای مدیریت
- `/stats`: مشاهده آمار لحظه‌ای دیتابیس و وضعیت اجرای خزنده
- `/crawl [تعداد]`: شروع خزش در پس‌زمینه (مثلاً `/crawl 50`)
- `/stop`: توقف امن خزنده در حال اجرا
- `/add <ch1> [ch2 ...]`: افزودن کانال‌های جدید به صف `pending`
- `/check <username>`: بررسی فوری یک کانال و ذخیره نتیجه در دیتابیس و JSONL
- `/search <عبارت>`: جستجو در نام کاربری، عنوان و توضیحات کانال‌ها
- `/latest [تعداد]`: نمایش آخرین کانال‌های فارسی ثبت‌شده
- `/top [تعداد]`: نمایش برترین کانال‌های فارسی بر اساس تعداد اعضا
- `/hubs [تعداد]`: نمایش برترین هاب‌ها بر اساس تعداد کانال‌های کشف‌شده
- `/requeue`: بازگرداندن کانال‌های خطادار به صف انتظار
- `/logs [تعداد خط]`: نمایش آخرین خط‌های لاگ
- `/export [وضعیت]`: دریافت فایل خروجی `JSONL` به صورت سند تلگرامی

## اجرای دائمی با `systemd`

برای اجرای ۲۴/۷ خزنده، داشبورد و ربات تلگرام روی سرور لینوکس می‌توانید فایل‌های سرویس `systemd` ایجاد کنید:

```ini
# /etc/systemd/system/telegram-crawler.service
[Unit]
Description=Persian Telegram Channel Crawler
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/root/projects/telegram_crawl
ExecStart=/usr/bin/python3 main.py --workers 6 --watch --idle-sleep 30 --db crawler.db --output channels_output.jsonl --log-file crawler.log
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/telegram-dashboard.service
[Unit]
Description=Persian Telegram Crawler Dashboard
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/root/projects/telegram_crawl
ExecStart=/usr/bin/python3 dashboard.py --db crawler.db --log-file crawler.log --host 127.0.0.1 --port 8080
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/telegram-bot.service
[Unit]
Description=Persian Telegram Crawler Bot
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/root/projects/telegram_crawl
ExecStart=/usr/bin/python3 bot.py --db crawler.db --log-file crawler.log
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

فعال‌سازی و اجرای سرویس‌ها:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now telegram-crawler telegram-dashboard telegram-bot
sudo systemctl status telegram-crawler telegram-dashboard telegram-bot
```
