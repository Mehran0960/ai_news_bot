# رندرر مستقل استخراج کلیپ (مرحلهٔ A)

این ماژول فقط از یک فایل ویدئویی متعلق به پروژه یا دارای مجوز قابل‌استفادهٔ تجاری، کلیپ‌های مستقل ۹:۱۶ می‌سازد. **هیچ جست‌وجو، دانلود ویدئوی دیگران، تولید سناریو، TTS یا انتشار خودکار انجام نمی‌دهد.** انتخاب معنایی لحظه‌ها در این مرحله باید در manifest ورودی و با امتیازهای صریح ثبت شود.

## قالب manifest

نمونهٔ حداقلی:

\`\`\`json
{
  "source_id": "owned-master-001",
  "source_duration_seconds": 420,
  "rights": {
    "basis": "owned",
    "commercial_use": true,
    "derivatives_allowed": true,
    "audio_cleared": true,
    "evidence_ref": "generation-record-001"
  },
  "segments": [
    {
      "id": "clip-01",
      "start_seconds": 42.0,
      "end_seconds": 78.0,
      "title": "عنوان مستقل کلیپ",
      "hook": "جملهٔ شروع جذاب و دقیق",
      "topic_key": "battery-life",
      "scores": {
        "hook": 0.92,
        "standalone": 0.94,
        "completeness": 0.90,
        "clarity": 0.96
      }
    }
  ]
}
\`\`\`

امتیازهای ورودی بین صفر و یک هستند. امتیاز ترکیبی از چهار معیار hook، مستقل‌بودن، کامل‌بودن پیام و وضوح محاسبه می‌شود. در حالت پیش‌فرض امتیاز کمتر از ۰٫۷۲، مدت کمتر از ۲۰ ثانیه یا بیشتر از ۶۰ ثانیه، بازهٔ خارج از ویدئوی مادر، شناسهٔ تکراری، برش هم‌پوشان و مدرک حقوق ناقص رد می‌شود. تنوع موضوعی در انتخاب اولویت دارد.

فیلدهای rights اجباری‌اند. بدون مشخص بودن مبنای مالکیت/مجوز، استفادهٔ تجاری، حق ساخت اثر مشتق و پاک بودن حقوق صدای داخل ویدئو، رندر آغاز نمی‌شود. مقدار evidence_ref باید به رکورد واقعی ساخت/مجوز اشاره کند؛ یک عبارت ساختگی مجوز ایجاد نمی‌کند.

## اجرا

از ریشهٔ مخزن:

\`\`\`bash
python affilio_radar/ai_video_factory/render_shorts.py \
  --source /path/to/owned-master.mp4 \
  --manifest /path/to/clip-candidates.json \
  --output-dir video_artifacts/ai_video_factory
\`\`\`

برای انتخاب و اعتبارسنجی بدون رندر:

\`\`\`bash
python affilio_radar/ai_video_factory/render_shorts.py \
  --source /path/to/owned-master.mp4 \
  --manifest /path/to/clip-candidates.json \
  --dry-run
\`\`\`

نیازمندی اجرایی: ffmpeg و ffprobe در PATH. ویدئو باید هم stream تصویر و هم صدا داشته باشد. خروجی با حفظ کل فریم اصلی روی پس‌زمینهٔ مات‌شده، ۱۰۸۰×۱۹۲۰، H.264/AAC و صدای نرمال‌شده ساخته می‌شود. کپشن‌گذاری سوخته‌شده، سناریوسازی، تحلیل transcript و adapterهای انتشار هنوز در مرحله‌های بعدی‌اند؛ هیچ انتشار پنهانی انجام نمی‌شود.

## آزمون

\`\`\`bash
cd affilio_radar
python -m unittest -v test_ai_video_factory_render_shorts.py
\`\`\`

وضعیت این ماژول در این مرحله: prototype رندر و انتخاب مبتنی بر manifest؛ بدون workflow زمان‌بندی‌شده، بدون اتصال به صف محصول و بدون انتشار عمومی.
