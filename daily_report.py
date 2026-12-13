import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_SERVICE_KEY = os.environ["SUPABASE_SERVICE_KEY"]
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def build_daily_stats() -> dict:
    sb = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)
    vn_tz = timezone(timedelta(hours=7))
    now_vn = datetime.now(vn_tz)
    today_str = now_vn.strftime("%Y-%m-%d")
    since_24h = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()

    # 1. Tổng tài khoản & tài khoản mới 24h qua
    profiles = sb.table("profiles").select("id,created_at,ai_used_month").execute().data or []
    total_users = len(profiles)
    new_users_24h = sum(1 for p in profiles if (p.get("created_at") or "") >= since_24h)
    total_ai_used_month = sum(int(p.get("ai_used_month") or 0) for p in profiles)

    # 2. Hoạt động uống thuốc hôm nay
    meds_today = (
        sb.table("medication_logs")
        .select("user_id,is_taken")
        .eq("log_date", today_str)
        .execute()
        .data
        or []
    )
    active_med_users = len({m["user_id"] for m in meds_today if m.get("is_taken")})
    taken_count = sum(1 for m in meds_today if m.get("is_taken"))

    # 3. Xét nghiệm & giấy tờ thêm mới trong 24h qua
    labs_24h = (
        sb.table("lab_results")
        .select("user_id")
        .gte("created_at", since_24h)
        .execute()
        .data
        or []
    )
    docs_24h = (
        sb.table("document_reminders")
        .select("user_id")
        .gte("created_at", since_24h)
        .execute()
        .data
        or []
    )

    return {
        "date_label": now_vn.strftime("%d/%m/%Y"),
        "total_users": total_users,
        "new_users_24h": new_users_24h,
        "active_med_users": active_med_users,
        "taken_count": taken_count,
        "labs_added_24h": len(labs_24h),
        "docs_added_24h": len(docs_24h),
        "total_ai_used_month": total_ai_used_month,
    }


def send_telegram_report(stats: dict) -> None:
    text = (
        f"📊 <b>BÁO CÁO NGÀY {stats['date_label']}</b>\n"
        f"<i>Ứng dụng: Sức khoẻ và giấy tờ</i>\n\n"
        f"👥 <b>Tổng tài khoản:</b> {stats['total_users']} (+{stats['new_users_24h']} hôm nay)\n"
        f"💊 <b>Tick uống thuốc hôm nay:</b> {stats['active_med_users']} người ({stats['taken_count']} lượt)\n"
        f"🧪 <b>Chỉ số xét nghiệm mới (24h):</b> {stats['labs_added_24h']} dòng\n"
        f"📅 <b>Mốc nhắc hạn mới (24h):</b> {stats['docs_added_24h']} mục\n"
        f"✨ <b>Tổng lượt quét AI tháng này:</b> {stats['total_ai_used_month']} lượt"
    )

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = json.dumps({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        result = json.loads(resp.read().decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError(f"Telegram API lỗi: {result}")


if __name__ == "__main__":
    data = build_daily_stats()
    send_telegram_report(data)
    print("Đã gửi báo cáo Telegram thành công:", data)