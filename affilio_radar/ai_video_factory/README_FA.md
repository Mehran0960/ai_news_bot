# کارخانهٔ ویدئوی اختصاصی فارسی — AI Video Factory

این ماژول، ویدئوی مادر را خودش تولید می‌کند. **منبع ویدئوی مادر، ویدئوی دانلودی دیگران نیست.** مسیر پایه چنین است:

1. یک بستهٔ شواهد `source_pack.json` از حداقل دو منبع معتبر و HTTPS؛
2. تولید سناریوی اصیل فارسی با `generate_script.py` و Gemini API؛
3. گویندگی فارسی محلی با `tiny_ava_tts.py` و مدل tiny-ava v2؛
4. تولید صحنه‌ها، تیترها و دیاگرام‌های اصیل با Pillow؛
5. تدوین master افقی ۱۶:۹ با FFmpeg؛
6. ساخت manifest زمان‌کدها و استخراج کلیپ‌های مستقل عمودی ۹:۱۶.

در نسخهٔ پایه، هیچ ویدئو یا تصویر stock لازم نیست. منابع وب برای صحت اطلاعات استفاده می‌شوند، نه برای برداشتن footage. اگر در نسخه‌ای بعدی stock اضافه شود، آن فایل باید مجوز تجاری و حق تغییر جداگانه داشته باشد و با URL/مجوز در manifest ثبت شود.

## فایل‌ها

- `generate_script.py`: تولید سناریو از روی source pack. مدل پیش‌فرض `gemini-3.5-flash-lite` و کلید از `AI_VIDEO_GEMINI_API_KEY` یا `GEMINI_API_KEY` خوانده می‌شود. در نبود کلید یا quota، هیچ سرویس پولی جایگزین نمی‌شود.
- `tiny_ava_tts.py`: دریافت فایل‌های runtime از commit پین‌شده و تولید WAV فارسی با Playwright/Chromium. فایل مدل تقریباً ۳۴٫۴ مگابایت است و بستهٔ G2P/lexicon هم دانلود می‌شود؛ همه در cache محلی قرار می‌گیرند.
- `master_video.py`: ساخت master افقی و کلیپ‌های عمودی از سناریو و WAVها.
- `render_shorts.py`: رندر کلیپ‌ها از ویدئوی مادر و حذف برش‌های تکراری/هم‌پوشان.

## کشف خودکار سوژه و ساخت بستهٔ شواهد

منبع‌یاب از دو RSS که در سیاست تحریریهٔ OfferChin مجاز شده‌اند فقط metadata دریافت می‌کند: عنوان، URL canonical، تاریخ انتشار و category. توضیحات، بدنهٔ مقاله، تصویر، فایل صوتی و ویدئو خوانده یا ذخیره نمی‌شوند. سپس Gemini با ابزار واقعی Google Search جست‌وجو می‌کند و بستهٔ شواهد را می‌سازد. URLهای خروجی فقط وقتی پذیرفته می‌شوند که در grounding metadata خود پاسخ Google Search حضور داشته باشند؛ حداقل دو منبع لازم است.

برای انتخاب خودکار بالاترین نامزد RSS:

```bash
export AI_VIDEO_GEMINI_API_KEY="..."
python affilio_radar/ai_video_factory/source_scout.py \
  --topic auto \
  --output video_artifacts/ai_video_factory/source_pack.json \
  --report video_artifacts/ai_video_factory/research_report.json
```

یا موضوع مشخص بده:

```bash
python affilio_radar/ai_video_factory/source_scout.py \
  --topic "روش‌های بررسی سلامت باتری گوشی" \
  --output video_artifacts/ai_video_factory/source_pack.json
```

سپس سناریو و ویدئو را بساز:

```bash
python affilio_radar/ai_video_factory/generate_script.py \
  --source-pack video_artifacts/ai_video_factory/source_pack.json \
  --output video_artifacts/ai_video_factory/script.json

python affilio_radar/ai_video_factory/master_video.py \
  --spec video_artifacts/ai_video_factory/script.json \
  --output-dir video_artifacts/ai_video_factory \
  --voice parisa
```

منبع‌یاب فقط به یک موضوع ورودی نیاز ندارد: با `--topic auto` خودش از RSSهای مجاز یک سوژه انتخاب می‌کند. با این حال، کیفیت factها و ارتباطشان با نیاز واقعی مخاطب همچنان باید در پایلوت با نمونه‌های واقعی ارزیابی شود؛ وجود URL در grounding metadata به‌تنهایی تضمین صددرصدی صحت هر ادعا نیست. هیچ Cron یا انتشار عمومی از این دستورها فعال نشده است.

## مجوز صدا و گرافیک

مدل tiny-ava v2 در Hugging Face با مجوز CC BY 4.0 منتشر شده و برای استفادهٔ تجاری، انتساب لازم دارد. این انتساب در صفحهٔ پایانی و فایل توضیحات ویدئو ثبت می‌شود:

**Powered by tiny-ava (Mehdi Allahyari / OncillaAI)** — https://huggingface.co/mehdi-hf/tiny-ava

مدل از commit زیر pin شده و در repository کپی نشده است:

`188fd27c7df8a3672f06ccc172885916256b87e6`

فونت‌های داخلی پروژه تحت SIL Open Font License 1.1 هستند. گرافیک‌ها با کد و اشکال اختصاصی ساخته می‌شوند.

## آماده‌سازی منبع حقیقت

ابتدا یک source pack بر اساس template بساز:

```bash
cp affilio_radar/ai_video_factory/source_pack_template.json source_pack.json
```

هر منبع باید شناسهٔ یکتا، عنوان، URL معتبر HTTPS و حداقل یک `verified_facts` داشته باشد. facts باید از منبع واقعاً بررسی شده باشند؛ پر کردن آن با حدس یا متن نامطمئن مجاز نیست.

## ساخت سناریو و ویدئو

کلید Gemini را فقط به‌صورت GitHub Secret یا environment امن تعریف کن؛ هرگز در repository، فایل JSON یا log ننویس:

```bash
export AI_VIDEO_GEMINI_API_KEY="..."
python affilio_radar/ai_video_factory/generate_script.py \
  --source-pack source_pack.json \
  --output script.json

python affilio_radar/ai_video_factory/master_video.py \
  --spec script.json \
  --output-dir video_artifacts/ai_video_factory \
  --voice parisa
```

پیش‌نیاز اجرای کامل: Python 3.12، FFmpeg، Playwright، Chromium و اتصال اینترنت برای دریافت مدل پین‌شده و ONNX Runtime Web. بعد از دریافت مدل، سنتز صدا در Chromium محلی و بدون API TTS انجام می‌شود.

## خروجی‌ها

- `master_16x9.mp4`: ویدئوی مادر اختصاصی افقی؛
- `shorts/*.mp4`: کلیپ‌های عمودی ۱۰۸۰×۱۹۲۰، در صورت وجود برش ۲۰ تا ۶۰ ثانیه‌ای واجدشرایط؛
- `master_manifest.json`: منبع‌ها، صحنه‌ها، زمان‌کدها، مجوز و نتیجهٔ انتخاب؛
- `clip_candidates.json`: مدرک حقوق و نامزدهای برش؛
- `video_description.txt`: منابع و attribution قابل استفاده در توضیحات مقصد.

## آزمون

```bash
cd affilio_radar
python -m unittest -v \
  test_ai_video_factory_render_shorts.py \
  test_ai_video_factory_master.py
```

برای smoke test واقعی TTS و master از workflow دستی یا PR استفاده می‌شود. تست در هیچ مرحله‌ای آپلود یا انتشار عمومی انجام نمی‌دهد.

## مرز فعلی

- `source_scout.py` ساخته شده است: metadata دو RSS مجاز (دیجی‌کالا مگ و زومیت) را برای کشف سوژه می‌خواند و با Google Search grounding در Gemini حداقل دو منبع و facts مرتبط را به source pack تبدیل می‌کند. این کنترل، وجود URL در grounding را می‌سنجد و **fact-check مستقل یا تضمین صحت قطعی ادعاها نیست**.
- workflow دستی `.github/workflows/ai-video-factory-build.yml` مسیر کامل source scout → سناریوی اصیل → TTS فارسی → master و Shorts را اجرا می‌کند. برای آن باید Secret با نام `AI_VIDEO_GEMINI_API_KEY` یا `GEMINI_API_KEY` تعریف شده باشد.
- مدل پیش‌فرض `gemini-3.5-flash-lite` است؛ دسترسی و هزینه/سهمیه به وضعیت پروژهٔ Google وابسته است و رایگان بودن دائمی تضمین نمی‌شود. fallback پولی خودکار وجود ندارد.
- workflow فقط دستی است؛ schedule، آپلود و انتشار عمومی ندارد. خروجی به‌صورت artifact خصوصی GitHub Actions نگهداری می‌شود.
- هر ادعای حساس/متغیر باید پیش از انتشار بازبینی شود؛ صف‌های زندهٔ OfferChin و Filo و تنظیمات تبدیل مفید تغییر نمی‌کنند.
