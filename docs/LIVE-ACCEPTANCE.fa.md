# راهنمای آزمون پذیرش زنده AI-Reporter

آزمون‌های زنده در `tests/integration/test_live_acceptance.py` قرار دارند. این آزمون‌ها فقط زمانی اجرا می‌شوند که متغیرهای محیطی لازم تنظیم شده باشند؛ در CI عمومی بدون این متغیرها به‌صورت skip گزارش می‌شوند.

## پیش‌نیازها

- SQL Server مقصد با login اختصاصی فقط‌خواندنی؛ حساب نباید عضو `sysadmin` یا `db_owner` باشد و نباید مجوز INSERT/UPDATE/DELETE/ALTER داشته باشد.
- ODBC Driver 18 for SQL Server یا درایور سازگار نصب‌شده.
- Ollama محلی در دسترس و مدل موردنظر از قبل نصب‌شده.
- دسترسی metadata و SELECT برای اسکن و نمونه‌گیری.

## تنظیم متغیرها در PowerShell

مقادیر را فقط در نشست محلی PowerShell تنظیم کنید؛ آن‌ها را در مخزن، فایل commit‌شونده یا پیام گفتگو قرار ندهید.

```powershell
$env:AI_REPORTER_SQL_HOST = "SQL_SERVER_HOST"
$env:AI_REPORTER_SQL_PORT = "1433"
$env:AI_REPORTER_SQL_DATABASE = "DATABASE_NAME"
$env:AI_REPORTER_SQL_USERNAME = "READ_ONLY_LOGIN"
$env:AI_REPORTER_SQL_PASSWORD = "LOCAL_SECRET"
$env:AI_REPORTER_SQL_DRIVER = "ODBC Driver 18 for SQL Server"
$env:AI_REPORTER_SQL_ENCRYPT = "true"
$env:AI_REPORTER_SQL_TRUST_CERTIFICATE = "false"
$env:AI_REPORTER_OLLAMA_URL = "http://127.0.0.1:11434"
$env:AI_REPORTER_OLLAMA_MODEL = "INSTALLED_MODEL_NAME"
```

## اجرا

از ریشه مخزن:

```powershell
New-Item -ItemType Directory -Force artifacts | Out-Null
python -m pytest tests/integration/test_live_acceptance.py -v --junitxml=artifacts/live-acceptance.xml
```

## آزمون‌های اجراشده

1. اتصال به SQL Server و کنترل نبود مجوزهای نوشتن/مدیریت.
2. اسکن کاتالوگ و تطبیق شمارش مستقل اشیا.
3. پروفایل محدود داده و اعتبارسنجی aggregate-only نامزدهای مفهومی.
4. استنتاج واقعی حداکثر دو بسته با مدل Ollama روی شواهد پروفایل همان دیتابیس؛ کنترل موفقیت بسته‌ها، محدودماندن ارجاعات به شناسه‌های opaque معتبر و اجرای اعتبارسنجی مستقل در صورت تولید فرضیه.
5. کشف نامزدهای سربرگ/ردیف و اطمینان از وجود FK واقعی.
6. اتصال Ollama و اجرای پرسش سرتاسری که باید یک ردیف با مقدار `health_check=1` برگرداند؛ سؤال، SQL، ردیف نتیجه و پاسخ دستیار به‌صورت JUnit properties ثبت می‌شوند.

آزمون‌ها فقط SELECT اجرا می‌کنند. در صورت نبود جدول یا نامزد سربرگ/ردیف، آزمون مرتبط با توضیح skip می‌شود. نتیجه موفق این مجموعه، شواهد محیط همان اجراست و باید همراه با نسخه SQL Server، نام دیتابیس غیرمحرمانه، نسخه درایور، مدل Ollama و خروجی pytest ثبت شود. رمز عبور نباید در گزارش ثبت شود.

## مهلت اتصال و اجرای کوئری

مهلت برقراری اتصال از مهلت اجرای کوئری جداست. تابع اتصال به‌صورت پیش‌فرض
حداکثر ۱۰ ثانیه برای برقراری اتصال و ۶۰ ثانیه برای هر کوئری در نظر می‌گیرد.
این تفکیک برای دیتابیس‌هایی ضروری است که کوئری‌های کاتالوگ آن‌ها بیش از
۱۰ ثانیه زمان می‌برند. مقدار دوم از طریق آرگومان `query_timeout` در
`connect` قابل تنظیم است؛ هر دو مقدار باید مثبت باشند.

در آزمون زنده Rahkaran_sg3، کوئری فهرست اشیای کاتالوگ با مهلت ۱۰ ثانیه
timeout شد، اما همان کوئری با مهلت ۶۰ ثانیه در ۱۵٫۵۶ ثانیه و با ۲۸ ردیف
موفق شد. این مشاهده دلیل افزایش مهلت اجرای کوئری است و به معنی تغییر
مجوزهای دیتابیس یا اجرای عملیات نوشتن نیست.


## آزمون زنده گزارش ترکیبی دو SQL Server

برای اجرای تست `test_live_multi_source_sql_sum_uses_disjoint_read_only_database_scopes`، علاوه بر متغیرهای منبع اول، منبع دوم را در همان نشست PowerShell تنظیم کنید. منبع دوم باید دیتابیس متفاوتی باشد و از login جداگانه با مجوز SELECT فقط‌خواندنی استفاده کند:

```powershell
$env:AI_REPORTER_SQL2_HOST = "SECOND_SQL_SERVER_HOST"
$env:AI_REPORTER_SQL2_PORT = "1433"
$env:AI_REPORTER_SQL2_DATABASE = "SECOND_DATABASE_NAME"
$env:AI_REPORTER_SQL2_USERNAME = "SECOND_READ_ONLY_LOGIN"
$env:AI_REPORTER_SQL2_PASSWORD = "SECOND_LOCAL_SECRET"
$env:AI_REPORTER_SQL2_DRIVER = "ODBC Driver 18 for SQL Server"
$env:AI_REPORTER_SQL2_ENCRYPT = "true"
$env:AI_REPORTER_SQL2_TRUST_CERTIFICATE = "false"
```

این تست روی هر دو دیتابیس، `SUM(CAST(1 AS bigint)) FROM sys.objects` را اجرا می‌کند و سپس مسیر واقعی تجمیع امن را با قرارداد صریح همان تست می‌سنجد. انتظار می‌رود:
- هر دو login فاقد مجوز INSERT/UPDATE/DELETE/ALTER و عضویت sysadmin/db_owner باشند.
- دو هویت host/port/database متفاوت باشند.
- SQL، شناسه دیتابیس، snapshot، تعداد ردیف و ستون‌های خروجی در provenance هر منبع دقیقاً با نتیجه اجراشده تطبیق داشته باشند.
- مجموع نهایی برابر با جمع دو مقدار SQL Server باشد و سهم هر منبع جداگانه قابل ردیابی بماند.

این تست صرفاً smoke test مکانیزم چندمنبعی و provenance است؛ معنای تجاری، واحد، ارز یا عدم هم‌پوشانی داده‌های سازمانی را اثبات نمی‌کند. دامنه `sys.objects` به دیتابیس جاری محدود است و تست فقط برای دو هویت دیتابیس متمایز اجرا می‌شود. در صورت نبود هر چهار متغیر SQL2، تست skip می‌شود. رمزها نباید در فایل، گزارش JUnit یا commit ثبت شوند.

برای اجرای مجموعه پذیرش، همان دستور pytest بخش قبل کافی است؛ تست دوم در صورت تنظیم متغیرهای SQL2 به‌صورت خودکار فعال می‌شود.


آزمون استنتاج مفهومی زنده با همان متغیرهای SQL Server و Ollama اجرا می‌شود و فقط دو بسته اول را پردازش می‌کند؛ بنابراین اجرای آن بازسازی کامل ایندکس نیست. نتیجه این تست باید جداگانه بررسی شود و موفقیت آن صرفاً عملکرد استنتاج روی همان دو بسته و همان دیتابیس را تأیید می‌کند، نه صحت تمام مفاهیم دیتابیس.
