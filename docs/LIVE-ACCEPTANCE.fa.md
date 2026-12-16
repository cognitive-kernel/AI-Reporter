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
4. کشف نامزدهای سربرگ/ردیف و اطمینان از وجود FK واقعی.
5. اتصال Ollama و اجرای پرسش سرتاسری که باید یک ردیف با مقدار `health_check=1` برگرداند؛ سؤال، SQL، ردیف نتیجه و پاسخ دستیار به‌صورت JUnit properties ثبت می‌شوند.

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
