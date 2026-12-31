# درگاه اختصاصی Conversion Postback افیلیو

این Worker جدا از ردیاب کلیک و مسیر انتشار OfferChin است. فقط `POST /postback/affilio` را می‌پذیرد، توکن `X-Affilio-Token` را بررسی می‌کند و رویدادهای `pending`، `approved` و `declined` را به‌صورت append-only در D1 ذخیره می‌کند.

## امنیت و رفتار

- تا قبل از ثبت توکن واقعی افیلیو، همهٔ Postbackها با 503 رد می‌شوند تا افیلیو retry کند.
- فقط درخواست HTTPS، JSON و دارای توکن صحیح پذیرفته می‌شود.
- کلید idempotency برابر `conversion_id + status` است.
- فقط فیلدهای شناخته‌شده ذخیره می‌شوند؛ payload خام، IP، User-Agent و Headerها ذخیره نمی‌شوند.
- هیچ مسیر عمومی گزارش مالی یا خواندن رکوردها وجود ندارد.
- مسیر خرید همچنان لینک مستقیم Aflo است؛ Worker واسطهٔ کلیک خرید نیست.

## استقرار

1. تست‌ها: `node --test affilio_radar/conversion_inbox/test_worker.mjs`
2. Migration: `npx wrangler@4 d1 migrations apply affiliate-deal-radar --remote --config affilio_radar/conversion_inbox/wrangler.toml`
3. Deploy: `npx wrangler@4 deploy --config affilio_radar/conversion_inbox/wrangler.toml`
4. پس از تأیید آدرس HTTPS توسط پشتیبانی افیلیو، توکن دریافتی فقط به‌صورت Worker Secret با نام `AFFILIO_POSTBACK_TOKEN` ثبت شود.
5. سپس URL زیر در پنل/پشتیبانی افیلیو ثبت شود: `https://affilio-conversion-inbox.m-hoseyni-6966.workers.dev/postback/affilio`.

هیچ Secret، credential یا توکن نباید وارد GitHub شود.
