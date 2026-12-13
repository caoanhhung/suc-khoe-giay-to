import json
import math
from datetime import date, datetime, timedelta, timezone
import pandas as pd
import plotly.express as px
from PIL import Image
import streamlit as st
from supabase import create_client
from google import genai
from google.genai import types

st.set_page_config(page_title="Sức khoẻ và giấy tờ", page_icon="🩺", layout="centered")
from privacy_ui import (
    delete_all_user_records,
    render_delete_data_section,
    render_privacy_section,
    render_upload_privacy_note,
)
MAX_FILES_PER_UPLOAD = 5
MAX_TOTAL_UPLOAD_MB = 15
DEFAULT_FREE_AI_LIMIT = 5

TIME_SLOTS = [
    "Sáng - Trước ăn (06:30)",
    "Sáng - Sau ăn (08:00)",
    "Trưa - Sau ăn (12:00)",
    "Chiều (16:00)",
    "Tối (20:00)",
    "Trước ngủ (21:30)",
]

SLOT_ICONS = {
    "Sáng - Trước ăn (06:30)": "🌅",
    "Sáng - Sau ăn (08:00)": "☀️",
    "Trưa - Sau ăn (12:00)": "🍱",
    "Chiều (16:00)": "🌤️",
    "Tối (20:00)": "🌙",
    "Trước ngủ (21:30)": "🛌",
}

LEGACY_SLOT_MAP = {
    "Sáng - Trước ăn": "Sáng - Trước ăn (06:30)",
    "Sáng - Sau ăn": "Sáng - Sau ăn (08:00)",
    "Trưa - Sau ăn": "Trưa - Sau ăn (12:00)",
    "Chiều": "Chiều (16:00)",
    "Tối / 20h": "Tối (20:00)",
    "Tối": "Tối (20:00)",
    "Trước ngủ": "Trước ngủ (21:30)",
}

QUICK_FALLBACK_MEANINGS = {
    "bk": "Xét nghiệm tìm virus BK; 'ÂM TÍNH' hoặc 0 Copies/ml nghĩa là chưa phát hiện virus trong mẫu.",
    "jc": "Xét nghiệm tìm virus JC; 'ÂM TÍNH' hoặc 0 Copies/ml nghĩa là chưa phát hiện virus trong mẫu.",
    "egfr": "Ước tính mức lọc cầu thận; số thấp hơn thường phản ánh độ lọc của thận giảm.",
    "creatinin": "Phản ánh mức độ lọc thải chất cặn qua thận; tăng cao thường cho thấy thận lọc chậm hơn.",
    "creatinine": "Phản ánh mức độ lọc thải chất cặn qua thận; tăng cao thường cho thấy thận lọc chậm hơn.",
    "acid uric": "Chất thải khi cơ thể phân giải purin; mức cao dễ liên quan lắng đọng urat hoặc thận.",
    "uric": "Chất thải khi cơ thể phân giải purin; mức cao dễ liên quan lắng đọng urat hoặc thận.",
    "cl-": "Ion Clorua (điện giải), tham gia cân bằng dịch và điện giải của cơ thể.",
    "tacrolimus": "Nồng độ thuốc chống thải ghép trong máu cần giữ ở mức an toàn theo chỉ định.",
    "fk506": "Nồng độ thuốc chống thải ghép trong máu cần giữ ở mức an toàn theo chỉ định.",
}


def clean_str(val) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    s = str(val).strip()
    if s.lower() in ("nan", "none", "null", "<na>", "nat"):
        return ""
    return s


def normalize_slot(slot_val) -> str:
    raw = clean_str(slot_val)
    if raw in TIME_SLOTS:
        return raw
    if raw in LEGACY_SLOT_MAP:
        return LEGACY_SLOT_MAP[raw]
    low = raw.lower()
    if "trước ăn" in low:
        return "Sáng - Trước ăn (06:30)"
    if "sáng" in low:
        return "Sáng - Sau ăn (08:00)"
    if "trưa" in low:
        return "Trưa - Sau ăn (12:00)"
    if "chiều" in low:
        return "Chiều (16:00)"
    if "ngủ" in low:
        return "Trước ngủ (21:30)"
    if "tối" in low or "20h" in low or "20:00" in low:
        return "Tối (20:00)"
    return "Sáng - Sau ăn (08:00)"


def safe_float(val):
    if val is None:
        return None
    if isinstance(val, float):
        return None if math.isnan(val) else float(val)
    if isinstance(val, (int, float)):
        return float(val)
    s = clean_str(val).replace(",", ".")
    if not s:
        return None
    try:
        num = float(s)
        return None if math.isnan(num) else num
    except ValueError:
        return None


def get_threshold_advice(val: float, r_min, r_max) -> str | None:
    if r_max is not None and val > r_max:
        return "Cao hơn ngưỡng trên trên phiếu — nên trao đổi thêm với bác sĩ khi tái khám."
    if r_min is not None and val < r_min:
        return "Thấp hơn ngưỡng dưới trên phiếu — nên trao đổi thêm với bác sĩ khi tái khám."
    return None


@st.cache_resource
def init_gemini():
    return genai.Client(api_key=st.secrets["GEMINI_API_KEY"])


gemini_client = init_gemini()


def create_anon_supabase():
    return create_client(st.secrets["SUPABASE_URL"], st.secrets["SUPABASE_KEY"])


def get_user_supabase():
    """Tạo Supabase client riêng theo access_token của user hiện tại để RLS phân quyền chuẩn."""
    sb = create_anon_supabase()
    access_token = st.session_state.get("sb_access_token")
    if access_token:
        sb.postgrest.auth(access_token)
    return sb


def logout_user():
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    st.rerun()


def ensure_and_load_profile(sb, user_id: str, email: str) -> dict:
    """Lấy hoặc khởi tạo profile của user và tự reset lượt AI nếu đã sang tháng mới."""
    current_ym = date.today().strftime("%Y-%m")
    res = sb.table("profiles").select("*").eq("id", user_id).execute()
    rows = res.data or []

    if not rows:
        new_prof = {
            "id": user_id,
            "email": email,
            "plan": "free",
            "ai_limit_month": DEFAULT_FREE_AI_LIMIT,
            "ai_used_month": 0,
            "quota_month": current_ym,
        }
        sb.table("profiles").insert(new_prof).execute()
        return new_prof

    prof = rows[0]
    updates = {}

    # Kiểm tra hạn Pro nếu có đặt ngày hết hạn
    pro_until_str = clean_str(prof.get("pro_until"))
    if prof.get("plan") == "pro" and pro_until_str:
        try:
            if date.today() > date.fromisoformat(pro_until_str):
                updates["plan"] = "free"
                updates["ai_limit_month"] = DEFAULT_FREE_AI_LIMIT
        except ValueError:
            pass

    # Reset bộ đếm khi bước sang tháng mới
    if clean_str(prof.get("quota_month")) != current_ym:
        updates["quota_month"] = current_ym
        updates["ai_used_month"] = 0

    if updates:
        sb.table("profiles").update(updates).eq("id", user_id).execute()
        prof.update(updates)

    return prof


def consume_ai_quota(sb, profile: dict) -> tuple[bool, str]:
    """Kiểm tra & trừ 1 lượt quét AI trong tháng. Trả về (được_phép, thông_báo)."""
    limit_val = int(profile.get("ai_limit_month") or DEFAULT_FREE_AI_LIMIT)
    used_val = int(profile.get("ai_used_month") or 0)

    if used_val >= limit_val:
        return (
            False,
            f"Bạn đã dùng hết {used_val}/{limit_val} lượt quét AI trong tháng này. "
            "Mở mục '☕ Ủng hộ / Mở thêm lượt' ở đầu trang để nâng hạn mức.",
        )

    new_used = used_val + 1
    sb.table("profiles").update({"ai_used_month": new_used}).eq("id", profile["id"]).execute()
    profile["ai_used_month"] = new_used
    return True, f"Còn {max(limit_val - new_used, 0)}/{limit_val} lượt AI trong tháng."


def build_media_parts(uploaded_files):
    """Kiểm tra giới hạn số file/dung lượng và chuyển thành media parts cho Gemini."""
    if not uploaded_files:
        return [], [], None
    if not isinstance(uploaded_files, list):
        uploaded_files = [uploaded_files]

    if len(uploaded_files) > MAX_FILES_PER_UPLOAD:
        return [], [], f"Chỉ chọn tối đa {MAX_FILES_PER_UPLOAD} file mỗi lần để tránh quá tải."

    total_bytes = sum(getattr(f, "size", 0) for f in uploaded_files)
    if total_bytes > MAX_TOTAL_UPLOAD_MB * 1024 * 1024:
        return [], [], f"Tổng dung lượng file vượt quá {MAX_TOTAL_UPLOAD_MB}MB. Vui lòng chọn ít trang hơn."

    media_parts = []
    preview_images = []
    for f in uploaded_files:
        mime = getattr(f, "type", None) or "image/jpeg"
        if mime.startswith("image/"):
            img = Image.open(f)
            media_parts.append(img)
            preview_images.append(img)
        else:
            media_parts.append(
                types.Part.from_bytes(data=f.getvalue(), mime_type=mime)
            )
    return media_parts, preview_images, None


def call_gemini_json(media_parts, prompt: str):
    parts = (
        media_parts
        if isinstance(media_parts, list)
        else ([media_parts] if media_parts else [])
    )
    contents = [*parts, prompt] if parts else [prompt]
    resp = gemini_client.models.generate_content(
        model="gemini-2.5-flash",
        contents=contents,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    raw_text = (resp.text or "").strip()
    return json.loads(raw_text), raw_text


def quick_fallback_meaning(metric_name: str, unit_str: str = "") -> str:
    low = f"{metric_name or ''} {unit_str or ''}".lower()
    for k, desc in QUICK_FALLBACK_MEANINGS.items():
        if k in low:
            return desc
    return "Chỉ số/kết quả theo dõi sức khỏe; nên đối chiếu thêm cùng bác sĩ điều trị."


def explain_metric_with_ai(
    sb,
    metric_name: str,
    val: float,
    unit: str,
    r_min,
    r_max,
    row_id=None,
) -> tuple[str, str]:
    cache_map = st.session_state.setdefault("ai_metric_explanations", {})
    cache_key = f"{metric_name}|{val:g}|{unit}|{r_min}|{r_max}"

    if cache_key in cache_map:
        cached = cache_map[cache_key]
        m_clean = clean_str(cached.get("meaning"))
        a_clean = clean_str(cached.get("advice"))
        if m_clean and a_clean:
            return m_clean, a_clean

    prompt = f"""
    Bạn là trợ lý giải thích kết quả y khoa bằng tiếng Việt cực kỳ ngắn gọn, dễ hiểu cho người bệnh.
    Không chẩn đoán bệnh thay bác sĩ, không khuyên tự ý đổi liều thuốc.
    Hãy giải thích cho mục sau:
    - Tên chỉ số / xét nghiệm / siêu âm: {metric_name}
    - Giá trị: {val:g} {unit}
    - Ngưỡng tham chiếu: min={r_min}, max={r_max}

    Trả về JSON thuần đúng 2 trường:
    {{
      "short_meaning": "1 câu ngắn gọn (tối đa 22 từ) giải thích chỉ số/kết quả này có ý nghĩa gì.",
      "action_advice": "1 câu ngắn gọn (tối đa 20 từ) lời khuyên hoặc lưu ý khi trao đổi bác sĩ."
    }}
    """
    try:
        data, _ = call_gemini_json([], prompt)
        meaning = clean_str(data.get("short_meaning")) or quick_fallback_meaning(metric_name, unit)
        advice = clean_str(data.get("action_advice")) or (
            get_threshold_advice(val, r_min, r_max)
            or "Nên mang kết quả đối chiếu cùng bác sĩ khi tái khám."
        )
    except Exception:
        meaning = quick_fallback_meaning(metric_name, unit)
        advice = (
            get_threshold_advice(val, r_min, r_max)
            or "Nên mang kết quả đối chiếu cùng bác sĩ khi tái khám."
        )

    cache_map[cache_key] = {"meaning": meaning, "advice": advice}

    if row_id is not None:
        try:
            sb.table("lab_results").update({
                "short_meaning": meaning,
                "action_advice": advice,
            }).eq("id", row_id).execute()
        except Exception:
            pass

    return meaning, advice


def summarize_extracted_labs(metrics: list) -> dict:
    qualitative = []
    out_of_range = []
    numeric_count = 0

    for m in metrics or []:
        name = clean_str(m.get("metric_name"))
        res_txt = clean_str(m.get("result_text"))
        val = safe_float(m.get("metric_value"))
        r_min = safe_float(m.get("ref_min"))
        r_max = safe_float(m.get("ref_max"))

        if res_txt and any(k in res_txt.upper() for k in ["ÂM TÍNH", "DƯƠNG TÍNH", "NEGATIVE", "POSITIVE"]):
            qualitative.append(f"{name}: {res_txt}")
        elif val is not None:
            numeric_count += 1
            if r_min is not None and val < r_min:
                out_of_range.append(f"{name} ({val} < {r_min})")
            elif r_max is not None and val > r_max:
                out_of_range.append(f"{name} ({val} > {r_max})")

    return {
        "total": len(metrics or []),
        "numeric_count": numeric_count,
        "qualitative": qualitative,
        "out_of_range": out_of_range,
    }


# =========================================================
# MÀN HÌNH ĐĂNG NHẬP / ĐĂNG KÝ (NẾU CHƯA CÓ PHIÊN)
# =========================================================
if not st.session_state.get("sb_access_token") or not st.session_state.get("sb_user_id"):
    st.markdown(
        "<div style='font-size:1.4rem;font-weight:700;margin:0.5rem 0 0.25rem 0;'>🩺 Sức khoẻ và giấy tờ</div>",
        unsafe_allow_html=True,
    )
    st.caption("Quản lý lịch uống thuốc, chỉ số xét nghiệm và nhắc lịch tái khám riêng tư.")

    auth_tab1, auth_tab2 = st.tabs(["🔐 Đăng nhập", "✨ Tạo tài khoản mới"])

    with auth_tab1:
        with st.form("login_form"):
            login_email = st.text_input("Email", placeholder="ban@email.com")
            login_pass = st.text_input("Mật khẩu", type="password")
            if st.form_submit_button("Đăng nhập", use_container_width=True):
                if not login_email.strip() or not login_pass:
                    st.warning("Vui lòng nhập đầy đủ Email và Mật khẩu.")
                else:
                    try:
                        auth_sb = create_anon_supabase()
                        res = auth_sb.auth.sign_in_with_password({
                            "email": login_email.strip().lower(),
                            "password": login_pass,
                        })
                        if res.session and res.user:
                            st.session_state["sb_access_token"] = res.session.access_token
                            st.session_state["sb_user_id"] = res.user.id
                            st.session_state["sb_user_email"] = res.user.email
                            st.rerun()
                        else:
                            st.error("Không thể khởi tạo phiên đăng nhập. Vui lòng thử lại.")
                    except Exception as e:
                        st.error(f"Đăng nhập thất bại: {e}")

    with auth_tab2:
        with st.form("signup_form"):
            reg_email = st.text_input("Email đăng ký", placeholder="ban@email.com")
            reg_pass = st.text_input("Mật khẩu (tối thiểu 6 ký tự)", type="password")
            reg_pass2 = st.text_input("Nhập lại mật khẩu", type="password")
            if st.form_submit_button("Tạo tài khoản miễn phí", use_container_width=True):
                if not reg_email.strip() or len(reg_pass) < 6:
                    st.warning("Vui lòng nhập Email hợp lệ và mật khẩu từ 6 ký tự trở lên.")
                elif reg_pass != reg_pass2:
                    st.warning("Mật khẩu nhập lại chưa khớp.")
                else:
                    try:
                        auth_sb = create_anon_supabase()
                        res = auth_sb.auth.sign_up({
                            "email": reg_email.strip().lower(),
                            "password": reg_pass,
                        })
                        if res.session and res.user:
                            st.session_state["sb_access_token"] = res.session.access_token
                            st.session_state["sb_user_id"] = res.user.id
                            st.session_state["sb_user_email"] = res.user.email
                            st.rerun()
                        elif res.user:
                            st.success("Đã tạo tài khoản! Hãy kiểm tra email xác nhận hoặc chuyển sang tab Đăng nhập.")
                        else:
                            st.error("Không thể đăng ký lúc này. Vui lòng thử lại.")
                    except Exception as e:
                        st.error(f"Đăng ký chưa thành công: {e}")

    st.stop()


# =========================================================
# ĐÃ ĐĂNG NHẬP: KHỞI TẠO CLIENT THEO USER + TẢI PROFILE
# =========================================================
supabase = get_user_supabase()
user_id = st.session_state["sb_user_id"]
user_email = st.session_state.get("sb_user_email") or ""

try:
    profile = ensure_and_load_profile(supabase, user_id, user_email)
except Exception:
    # Phòng trường hợp token hết hạn hoặc phiên không còn hợp lệ
    logout_user()

ai_used = int(profile.get("ai_used_month") or 0)
ai_limit = int(profile.get("ai_limit_month") or DEFAULT_FREE_AI_LIMIT)
plan_label = "PRO" if profile.get("plan") == "pro" else "FREE"

st.markdown(
    "<div style='font-size:1.35rem;font-weight:700;line-height:1.25;margin:0 0 0.25rem 0;'>🩺 Sức khoẻ và giấy tờ</div>",
    unsafe_allow_html=True,
)

# Thanh thông tin tài khoản & hạn mức AI gọn trên 1 hàng
u_col1, u_col2 = st.columns([2.3, 1])
u_col1.caption(f"👤 {user_email} · **{plan_label}** · Quét AI: **{ai_used}/{ai_limit}** lượt/tháng")
if u_col2.button("Đăng xuất", key="btn_logout", use_container_width=True):
    logout_user()

with st.expander(f"☕ Ủng hộ duy trì & mở thêm lượt quét AI (Còn {max(ai_limit - ai_used, 0)}/{ai_limit} lượt tháng này)", expanded=False):
    st.caption(
        "• **Gói Miễn phí:** Dùng không giới hạn check uống thuốc, biểu đồ chỉ số & nhắc hạn; tặng sẵn **5 lượt quét AI/tháng**.\n"
        "• **Ủng hộ tùy tâm / Mở rộng:** Chuyển khoản ủng hộ để mở thêm lượt quét đơn thuốc & phiếu xét nghiệm trong tháng."
    )
    donate_note = f"UNGHO {user_email}"
    st.code(donate_note, language="text")
    st.caption("Sao chép nội dung chuyển khoản trên (ghi rõ email) để hệ thống cộng thêm lượt quét cho tài khoản của bạn.")
    if st.button("📩 Tôi đã chuyển khoản ủng hộ", key="btn_notify_donate", use_container_width=True):
        st.success("Cảm ơn bạn đã ủng hộ! Hạn mức lượt AI của tài khoản sẽ được cập nhật sớm.")

with st.expander("🔒 Quyền riêng tư & Xóa dữ liệu cá nhân", expanded=False):
    render_privacy_section(
        app_name="Sức khoẻ và giấy tờ",
        contact_info="Nhắn trực tiếp cho Hùng nếu cần hỗ trợ hoặc góp ý về quyền riêng tư.",
    )
    st.markdown("")
    render_delete_data_section(
        user_id=user_id,
        delete_user_data_callback=lambda uid: delete_all_user_records(supabase, uid),
    )

tab1, tab2, tab3 = st.tabs([
    "💊 Lịch thuốc",
    "🧪 Xét nghiệm",
    "📄 Nhắc hạn",
])

# =========================================================
# TAB 1: LỊCH THUỐC THEO GIỜ
# =========================================================
with tab1:
    if "selected_med_date" not in st.session_state:
        st.session_state["selected_med_date"] = date.today()

    selected_date: date = st.session_state["selected_med_date"]
    selected_date_str = selected_date.isoformat()

    res = (
        supabase.table("medication_logs")
        .select("*")
        .eq("log_date", selected_date_str)
        .order("created_at")
        .execute()
    )
    meds = res.data or []

    with st.container(border=True):
        c_tip_title, c_tip_btn = st.columns([2.2, 1])
        c_tip_title.markdown("**💡 Gợi ý nhẹ hôm nay**")
        if c_tip_btn.button("Làm mới", key="btn_daily_tip", use_container_width=True):
            med_names = sorted(list({m["med_name"] for m in meds}))
            labs = (
                supabase.table("lab_results")
                .select("metric_name,metric_value,unit,test_date")
                .order("test_date", desc=True)
                .limit(10)
                .execute()
                .data
                or []
            )
            prompt = (
                "Dựa trên danh sách thuốc đang uống và vài chỉ số xét nghiệm gần nhất dưới đây, "
                "hãy viết ĐÚNG 1 lời khuyên lối sống ngắn gọn (tối đa 2 câu, tiếng Việt, giọng nhẹ nhàng, thực tế về ăn uống/giấc ngủ/vận động). "
                "Không chẩn đoán bệnh, không đổi liều thuốc, cuối câu nhắc tham khảo bác sĩ.\n"
                f"Thuốc: {med_names}\nXét nghiệm gần đây: {labs}"
            )
            try:
                resp = gemini_client.models.generate_content(
                    model="gemini-2.5-flash",
                    contents=prompt,
                )
                st.session_state["cached_daily_tip"] = clean_str(resp.text)
            except Exception as e:
                st.error(f"Lỗi gọi Gemini: {e}")

        if clean_str(st.session_state.get("cached_daily_tip")):
            st.success(st.session_state["cached_daily_tip"])
        else:
            st.caption("Bấm 'Làm mới' để nhận 1 nhắc nhở lối sống ngắn gọn theo hồ sơ.")

    today_d = date.today()
    day_options = [
        f"◀ {(today_d - timedelta(days=1)).strftime('%d/%m')}",
        f"Hôm nay ({today_d.strftime('%d/%m')})",
        f"{(today_d + timedelta(days=1)).strftime('%d/%m')} ▶",
    ]
    day_map = {
        day_options[0]: today_d - timedelta(days=1),
        day_options[1]: today_d,
        day_options[2]: today_d + timedelta(days=1),
    }

    def _on_segmented_change():
        opt = st.session_state.get("day_segmented")
        if opt in day_map:
            st.session_state["selected_med_date"] = day_map[opt]
            st.session_state["quick_date_picker"] = day_map[opt]

    def _on_quick_date_change():
        picked = st.session_state.get("quick_date_picker")
        if picked:
            st.session_state["selected_med_date"] = picked
            st.session_state["day_segmented"] = next(
                (k for k, v in day_map.items() if v == picked),
                None,
            )

    if "day_segmented" not in st.session_state:
        st.session_state["day_segmented"] = next(
            (k for k, v in day_map.items() if v == selected_date),
            day_options[1],
        )

    st.segmented_control(
        "Chọn ngày xem lịch",
        options=day_options,
        label_visibility="collapsed",
        key="day_segmented",
        on_change=_on_segmented_change,
    )

    with st.expander(
        f"📅 Đang xem: {selected_date.strftime('%d/%m/%Y')} — Chọn ngày khác",
        expanded=(selected_date not in day_map.values()),
    ):
        st.date_input(
            "Chọn ngày bất kỳ",
            value=selected_date,
            key="quick_date_picker",
            on_change=_on_quick_date_change,
        )

    if not meds:
        st.info(
            f"Chưa có lịch thuốc cho ngày {selected_date.strftime('%d/%m/%Y')}. "
            "Mở 'Nhập đơn thuốc mới' bên dưới để chụp hoặc tải toa thuốc."
        )
    else:
        total_pills = len(meds)
        taken_pills = sum(1 for m in meds if m.get("is_taken"))
        st.progress(
            taken_pills / total_pills,
            text=f"Ngày {selected_date.strftime('%d/%m/%Y')} · Đã uống {taken_pills}/{total_pills} lượt thuốc",
        )

        hide_completed = st.toggle(
            "Chỉ hiện cữ chưa uống (thu gọn cữ đã xong)",
            value=True,
            key="toggle_hide_done_slots",
        )

        grouped = {slot: [] for slot in TIME_SLOTS}
        for m in meds:
            slot = normalize_slot(m.get("time_slot"))
            grouped[slot].append(m)

        active_slots = [s for s in TIME_SLOTS if grouped[s]]

        for slot in active_slots:
            slot_meds = grouped[slot]
            all_slot_done = all(bool(m.get("is_taken")) for m in slot_meds)
            icon = SLOT_ICONS.get(slot, "💊")

            if all_slot_done and hide_completed:
                with st.expander(f"✅ {icon} {slot} — Đã hoàn thành ({len(slot_meds)} loại)", expanded=False):
                    for m in slot_meds:
                        checked = st.checkbox(
                            f"**{m['med_name']}** — {m.get('dosage') or '1 liều'}",
                            value=bool(m.get("is_taken")),
                            key=f"med_done_{m['id']}",
                        )
                        if checked != bool(m.get("is_taken")):
                            taken_val = datetime.now(timezone.utc).isoformat() if checked else None
                            supabase.table("medication_logs").update(
                                {"is_taken": checked, "taken_at": taken_val}
                            ).eq("id", m["id"]).execute()
                            st.rerun()
                continue

            with st.container(border=True):
                h_col1, h_col2 = st.columns([2.1, 1.2])
                remain_cnt = sum(1 for m in slot_meds if not m.get("is_taken"))
                status_text = "Đã xong" if all_slot_done else f"Còn {remain_cnt} loại"
                h_col1.markdown(f"**{icon} {slot}** · *{status_text}*")

                if not all_slot_done:
                    if h_col2.button("✅ Xong cữ", key=f"done_slot_{selected_date_str}_{slot}", use_container_width=True):
                        now_iso = datetime.now(timezone.utc).isoformat()
                        for m in slot_meds:
                            if not m.get("is_taken"):
                                supabase.table("medication_logs").update(
                                    {"is_taken": True, "taken_at": now_iso}
                                ).eq("id", m["id"]).execute()
                        st.rerun()
                else:
                    if h_col2.button("↩️ Hoàn tác", key=f"undo_slot_{selected_date_str}_{slot}", use_container_width=True):
                        for m in slot_meds:
                            supabase.table("medication_logs").update(
                                {"is_taken": False, "taken_at": None}
                            ).eq("id", m["id"]).execute()
                        st.rerun()

                for m in slot_meds:
                    checked = st.checkbox(
                        f"**{m['med_name']}** — {m.get('dosage') or '1 liều'}",
                        value=bool(m.get("is_taken")),
                        key=f"med_{m['id']}",
                    )
                    if checked != bool(m.get("is_taken")):
                        taken_val = datetime.now(timezone.utc).isoformat() if checked else None
                        supabase.table("medication_logs").update(
                            {"is_taken": checked, "taken_at": taken_val}
                        ).eq("id", m["id"]).execute()
                        st.rerun()

        if taken_pills == total_pills:
            st.success(f"🎉 Bạn đã hoàn thành toàn bộ thuốc ngày {selected_date.strftime('%d/%m/%Y')}!")
            if st.button("➡️ Xem lịch ngày kế tiếp", use_container_width=True):
                st.session_state["selected_med_date"] = selected_date + timedelta(days=1)
                st.rerun()

    st.divider()

    with st.expander("📸 Nhập đơn thuốc mới (Tối đa 5 file · Trừ 1 lượt AI)", expanded=(len(meds) == 0)):
        t1_ups = st.file_uploader(
            "Chạm để chụp ảnh hoặc chọn 1–5 file toa thuốc (PNG, JPG, PDF)",
            type=["png", "jpg", "jpeg", "webp", "pdf"],
            accept_multiple_files=True,
            key="t1_upload",
        )
        render_upload_privacy_note()
        media_t1, preview_imgs_t1, err_t1 = build_media_parts(t1_ups)
        if err_t1:
            st.warning(err_t1)
        for idx, p_img in enumerate(preview_imgs_t1):
            st.image(p_img, caption=f"Trang / Ảnh toa thuốc {idx + 1}", use_container_width=True)

        if media_t1 and st.button("✨ Tự phân tách cữ uống & số ngày", key="btn_extract_meds", use_container_width=True):
            ok_quota, msg_quota = consume_ai_quota(supabase, profile)
            if not ok_quota:
                st.warning(msg_quota)
            else:
                med_prompt = """
                Hãy đọc kỹ tất cả ảnh/trang đơn thuốc đính kèm và trả về JSON thuần:
                {
                  "prescription_days": số nguyên ngày cấp thuốc (vd: 27, nếu không ghi thì mặc định 7),
                  "end_date": "YYYY-MM-DD hoặc null",
                  "re_exam_date": "YYYY-MM-DD ngày hẹn tái khám nếu có trên đơn, hoặc null",
                  "re_exam_note": "Tên phòng khám / nội dung tái khám ngắn gọn nếu có",
                  "clinic_location": "Nơi tái khám / bệnh viện / khoa / địa chỉ nếu có trên đơn hoặc giấy hẹn, hoặc null",
                  "medications": [
                    {
                      "med_name": "Tên thuốc + hàm lượng gốc trên đơn",
                      "dosage": "Liều mỗi lần uống (vd: 1 viên, 2 viên)",
                      "time_slot": "Bắt buộc chọn 1 trong: Sáng - Trước ăn (06:30), Sáng - Sau ăn (08:00), Trưa - Sau ăn (12:00), Chiều (16:00), Tối (20:00), Trước ngủ (21:30)"
                    }
                  ]
                }
                QUY TẮC QUAN TRỌNG:
                - Mỗi dòng trên đơn thuốc chỉ ứng với đúng số lần uống ghi trong dòng đó. Nếu 1 dòng thuốc ghi uống 2 lần/ngày (vd: 'sáng 1 viên, chiều 1 viên' hoặc 'sáng 1 viên, 20h tối 1 viên'), tách thành 2 mục riêng theo 2 buổi tương ứng.
                - Không tự ý nhân đôi hoặc gộp nhầm 2 dòng thuốc khác nhau.
                - Thuốc ghi 'trước ăn' đưa vào 'Sáng - Trước ăn (06:30)'; thuốc uống sáng thông thường đưa vào 'Sáng - Sau ăn (08:00)'; uống chiều đưa vào 'Chiều (16:00)'; uống tối hoặc 20h đưa vào 'Tối (20:00)'; trước ngủ đưa vào 'Trước ngủ (21:30)'.
                """
                try:
                    with st.spinner("Đang đọc đơn thuốc..."):
                        parsed_rx, _ = call_gemini_json(media_t1, med_prompt)
                    st.session_state["draft_rx"] = parsed_rx
                    st.info(msg_quota)
                except Exception as e:
                    st.error(f"Không bóc tách được đơn thuốc: {e}")

        if st.session_state.get("draft_rx"):
            rx = st.session_state["draft_rx"]
            st.caption("⚠️ Kiểm tra kỹ tên thuốc, hàm lượng và buổi uống trước khi lưu:")
            rx_meds = rx.get("medications") or []
            for item in rx_meds:
                item["time_slot"] = normalize_slot(item.get("time_slot"))

            df_meds_draft = pd.DataFrame(rx_meds)
            edited_meds = st.data_editor(
                df_meds_draft,
                num_rows="dynamic",
                use_container_width=True,
                column_config={
                    "time_slot": st.column_config.SelectboxColumn(
                        "Buổi / Giờ uống",
                        options=TIME_SLOTS,
                        required=True,
                    )
                },
                key="meds_editor",
            )

            c_d1, c_d2 = st.columns(2)
            start_apply = c_d1.date_input("Áp dụng từ ngày", value=selected_date, key="rx_start_date")
            default_days = min(int(rx.get("prescription_days") or 7), 60)
            num_days = c_d2.number_input("Số ngày tạo lịch", min_value=1, max_value=60, value=default_days, key="rx_num_days")

            re_exam_str = clean_str(rx.get("re_exam_date"))
            clinic_loc = clean_str(rx.get("clinic_location"))
            save_re_exam = False
            if re_exam_str:
                save_re_exam = st.checkbox(
                    f"📅 Lưu lịch tái khám ({re_exam_str}" + (f" · {clinic_loc}" if clinic_loc else "") + ")",
                    value=True,
                )

            if st.button("💾 Lưu lịch thuốc nhiều ngày", use_container_width=True):
                rows_to_insert = []
                valid_meds = []
                for _, r in edited_meds.iterrows():
                    name_val = clean_str(r.get("med_name"))
                    if name_val:
                        slot_val = normalize_slot(r.get("time_slot"))
                        valid_meds.append({
                            "med_name": name_val,
                            "dosage": clean_str(r.get("dosage")) or None,
                            "time_slot": slot_val,
                        })

                if valid_meds:
                    for offset in range(int(num_days)):
                        target_day = (start_apply + timedelta(days=offset)).isoformat()
                        for item in valid_meds:
                            rows_to_insert.append({
                                "user_id": user_id,
                                "log_date": target_day,
                                "med_name": item["med_name"],
                                "dosage": item["dosage"],
                                "time_slot": item["time_slot"],
                                "is_taken": False,
                            })

                    batch_size = 200
                    for i in range(0, len(rows_to_insert), batch_size):
                        supabase.table("medication_logs").insert(rows_to_insert[i : i + batch_size]).execute()

                    if save_re_exam and re_exam_str:
                        try:
                            date.fromisoformat(re_exam_str)
                            note_parts = ["Tự động tạo từ đơn thuốc"]
                            if clinic_loc:
                                note_parts.insert(0, f"Nơi khám: {clinic_loc}")
                            supabase.table("document_reminders").insert({
                                "user_id": user_id,
                                "doc_title": f"Tái khám {clean_str(rx.get('re_exam_note'))}".strip(),
                                "doc_category": "Y tế",
                                "expiry_date": re_exam_str,
                                "note": " · ".join(note_parts),
                            }).execute()
                        except ValueError:
                            pass

                    del st.session_state["draft_rx"]
                    st.success(f"Đã tạo lịch {len(valid_meds)} cữ/ngày trong {num_days} ngày!")
                    st.rerun()

    with st.expander("➕ Thêm lẻ 1 cữ thuốc"):
        with st.form("add_med_form", clear_on_submit=True):
            c1, c2 = st.columns([1.6, 1])
            med_name = c1.text_input("Tên thuốc *", placeholder="Ví dụ: Prednisolon")
            dosage = c2.text_input("Liều lượng", placeholder="1 viên")
            time_slot = st.selectbox("Buổi / Giờ uống", TIME_SLOTS)
            if st.form_submit_button("Thêm vào ngày đang xem", use_container_width=True):
                if med_name.strip():
                    supabase.table("medication_logs").insert({
                        "user_id": user_id,
                        "log_date": selected_date_str,
                        "med_name": med_name.strip(),
                        "dosage": dosage.strip() or None,
                        "time_slot": time_slot,
                        "is_taken": False,
                    }).execute()
                    st.rerun()
                else:
                    st.warning("Vui lòng nhập tên thuốc.")

# =========================================================
# TAB 2: XÉT NGHIỆM & BIỂU ĐỒ
# =========================================================
with tab2:
    all_labs = supabase.table("lab_results").select("*").order("test_date").execute().data or []

    if st.session_state.get("last_saved_lab_banner"):
        b = st.session_state["last_saved_lab_banner"]
        st.success(
            f"✅ Đã lưu **{b['count']}** kết quả ngày **{b['test_date']}** ({b['names_preview']})."
        )

    st.markdown("**📈 Theo dõi & đối chiếu chỉ số**")
    if all_labs:
        df_all = pd.DataFrame(all_labs)
        df_all["metric_value"] = pd.to_numeric(df_all["metric_value"], errors="coerce")
        df_all["parsed_date"] = pd.to_datetime(df_all["test_date"], errors="coerce")
        df_all = df_all.dropna(subset=["parsed_date", "metric_value"])

        metric_options = sorted(df_all["metric_name"].dropna().unique().tolist())

        pending_sel = st.session_state.pop("pending_metric_select", None)
        if pending_sel in metric_options:
            st.session_state["lab_metric_selector"] = pending_sel

        flagged_metrics = []
        for m_name, grp in df_all.groupby("metric_name"):
            grp_sorted = grp.sort_values(["parsed_date", "id"] if "id" in grp.columns else ["parsed_date"])
            last_r = grp_sorted.iloc[-1]
            v = float(last_r["metric_value"])
            lo = safe_float(last_r.get("ref_min"))
            hi = safe_float(last_r.get("ref_max"))
            if (hi is not None and v > hi) or (lo is not None and v < lo):
                flagged_metrics.append({
                    "name": m_name,
                    "val": v,
                    "unit": clean_str(last_r.get("unit")),
                    "lo": lo,
                    "hi": hi,
                })

        if flagged_metrics:
            with st.expander(f"⚠️ {len(flagged_metrics)} chỉ số ngoài ngưỡng — nên trao đổi bác sĩ", expanded=False):
                for fm in flagged_metrics:
                    note_dir = "cao hơn ngưỡng trên" if (fm["hi"] is not None and fm["val"] > fm["hi"]) else "thấp hơn ngưỡng dưới"
                    st.caption(f"• **{fm['name']}**: **{fm['val']:g} {fm['unit']}** ({note_dir})")

                st.caption("Chạm nhanh để xem chỉ số:")
                cols_q = st.columns(2)
                for idx_f, fm in enumerate(flagged_metrics):
                    if cols_q[idx_f % 2].button(
                        fm["name"],
                        key=f"btn_jump_{idx_f}_{fm['name']}",
                        use_container_width=True,
                    ):
                        st.session_state["pending_metric_select"] = fm["name"]
                        st.rerun()

        selected_metric = st.selectbox(
            "Chọn chỉ số / kết quả cần xem",
            metric_options,
            key="lab_metric_selector",
        )

        df_m = (
            df_all[df_all["metric_name"] == selected_metric]
            .sort_values(["parsed_date", "id"] if "id" in df_all.columns else ["parsed_date"])
            .reset_index(drop=True)
        )

        latest = df_m.iloc[-1]
        latest_val = float(latest["metric_value"])
        latest_unit = clean_str(latest.get("unit")) or "-"
        latest_date_str = latest["parsed_date"].strftime("%Y-%m-%d")
        r_min = safe_float(latest.get("ref_min"))
        r_max = safe_float(latest.get("ref_max"))

        db_meaning = clean_str(latest.get("short_meaning"))
        db_advice = clean_str(latest.get("action_advice"))

        if db_meaning and db_advice:
            meaning_txt, advice_txt = db_meaning, db_advice
        else:
            meaning_txt, advice_txt = explain_metric_with_ai(
                sb=supabase,
                metric_name=selected_metric,
                val=latest_val,
                unit=latest_unit,
                r_min=r_min,
                r_max=r_max,
                row_id=latest.get("id"),
            )

        st.caption(f"ℹ️ **Ý nghĩa:** {clean_str(meaning_txt) or quick_fallback_meaning(selected_metric, latest_unit)}")

        threshold_warn = get_threshold_advice(latest_val, r_min, r_max)
        clean_advice = clean_str(advice_txt)
        if threshold_warn:
            st.warning(f"⚠️ **Lưu ý:** {threshold_warn}")
        elif clean_advice:
            st.caption(f"💡 **Gợi ý:** {clean_advice}")

        if len(df_m) >= 2:
            prev_val = float(df_m.iloc[-2]["metric_value"])
            prev_date_str = df_m.iloc[-2]["parsed_date"].strftime("%Y-%m-%d")
            diff = latest_val - prev_val
            sign = "+" if diff > 0 else ""
            pct_str = f" ({sign}{diff / prev_val * 100:.1f}%)" if prev_val != 0 else ""
            delta_str = f"{sign}{diff:g}{pct_str}"
            delta_sub = f"So với {prev_date_str} ({prev_val:g})"
        else:
            delta_str = "Mốc đầu tiên"
            delta_sub = "Chưa có lần đo trước"

        if r_min is not None and r_max is not None:
            ref_str = f"{r_min:g} – {r_max:g}"
        elif r_max is not None:
            ref_str = f"≤ {r_max:g}"
        elif r_min is not None:
            ref_str = f"≥ {r_min:g}"
        else:
            ref_str = "Không có trên phiếu"

        c_m1, c_m2, c_m3 = st.columns(3)
        with c_m1.container(border=True):
            st.caption("Gần nhất")
            st.markdown(f"**{latest_val:g} {latest_unit}**")
            st.caption(latest_date_str)
        with c_m2.container(border=True):
            st.caption("Lần trước")
            st.markdown(f"**{delta_str}**")
            st.caption(delta_sub)
        with c_m3.container(border=True):
            st.caption("Ngưỡng")
            st.markdown(f"**{ref_str}**")
            st.caption(clean_str(latest.get("facility_name")) or "Tham chiếu")

        st.markdown(f"**{selected_metric}** · *Mốc {latest_date_str}*")

        df_plot = df_m.copy()
        df_plot["date_label"] = df_plot["parsed_date"].dt.strftime("%Y-%m-%d")

        if len(df_plot) == 1:
            fig = px.scatter(
                df_plot,
                x="date_label",
                y="metric_value",
                labels={"date_label": "Ngày xét nghiệm", "metric_value": f"Giá trị ({latest_unit})"},
            )
            fig.update_traces(marker=dict(size=12))
            pad = max(abs(latest_val) * 0.15, 0.2)
            fig.update_yaxes(range=[latest_val - pad, latest_val + pad])
        else:
            fig = px.line(
                df_plot,
                x="date_label",
                y="metric_value",
                markers=True,
                labels={"date_label": "Ngày xét nghiệm", "metric_value": f"Giá trị ({latest_unit})"},
            )

        fig.update_xaxes(type="category")
        fig.update_layout(height=275, margin=dict(l=10, r=10, t=12, b=10))
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    else:
        st.info("Chưa có dữ liệu xét nghiệm nào được lưu. Mở mục bên dưới để chụp hoặc tải phiếu xét nghiệm.")

    st.divider()
    with st.expander("📸 Nhập phiếu xét nghiệm / siêu âm (Tối đa 5 file · Trừ 1 lượt AI)", expanded=(len(all_labs) == 0)):
        t2_ups = st.file_uploader(
            "Chạm để chụp ảnh hoặc chọn 1–5 file xét nghiệm / siêu âm (PNG, JPG, PDF)",
            type=["png", "jpg", "jpeg", "webp", "pdf"],
            accept_multiple_files=True,
            key="t2_upload",
        )
        render_upload_privacy_note()
        facility = st.text_input("Nơi khám / Bệnh viện (tuỳ chọn)", placeholder="Ví dụ: Bệnh viện Chợ Rẫy")
        media_t2, preview_imgs_t2, err_t2 = build_media_parts(t2_ups)
        if err_t2:
            st.warning(err_t2)

        for idx, p_img in enumerate(preview_imgs_t2):
            st.image(p_img, caption=f"Phiếu / Kết quả {idx + 1}", use_container_width=True)

        if media_t2 and st.button("🔍 Tự trích xuất chỉ số / kết luận", key="btn_extract_labs", use_container_width=True):
            ok_quota, msg_quota = consume_ai_quota(supabase, profile)
            if not ok_quota:
                st.warning(msg_quota)
            else:
                extract_prompt = """
                Hãy đọc tất cả ảnh/tài liệu phiếu xét nghiệm hoặc phiếu siêu âm đính kèm (ưu tiên ngày lấy mẫu/thực hiện nếu có, hoặc ngày kết quả) và trả về JSON thuần:
                {
                  "test_date": "YYYY-MM-DD hoặc null nếu không rõ",
                  "metrics": [
                    {
                      "metric_name": "Tên xét nghiệm / chỉ số / mục siêu âm gọn chuẩn",
                      "result_text": "Kết quả gốc trên phiếu (vd: 'ÂM TÍNH', '7.2', hoặc kết luận siêu âm ngắn gọn)",
                      "metric_value": giá trị số nếu có số đo; nếu là 'ÂM TÍNH' / định tính / siêu âm không có số thì đặt 0.0,
                      "unit": "đơn vị đo hoặc trạng thái (vd: Copies/ml, mg/dL, mmol/L, mL/min/1.73m2, Siêu âm)",
                      "ref_min": số thực hoặc null,
                      "ref_max": số thực hoặc null,
                      "short_meaning": "Giải thích 1 câu ngắn gọn, dễ hiểu chỉ số/kết quả này nói về gì",
                      "action_advice": "1 câu ngắn gọn lời khuyên hoặc lưu ý trao đổi bác sĩ"
                    }
                  ]
                }
                Lấy mọi dòng xét nghiệm hoặc kết luận chính có tên và nội dung rõ ràng.
                """
                try:
                    with st.spinner("Đang đọc phiếu xét nghiệm..."):
                        parsed, raw_txt = call_gemini_json(media_t2, extract_prompt)
                    metrics_list = parsed.get("metrics") or []
                    if not metrics_list:
                        st.warning("AI chưa tìm thấy dòng xét nghiệm/kết luận nào trong ảnh. Bạn thử chụp cận vùng bảng hoặc kết luận.")
                    st.session_state["extracted_labs"] = parsed
                    st.info(msg_quota)
                except json.JSONDecodeError:
                    st.error("Phản hồi từ AI không đúng định dạng JSON.")
                    st.code(raw_txt if "raw_txt" in locals() else "")
                except Exception as e:
                    st.error(f"Không trích xuất được dữ liệu: {e}")

        if "extracted_labs" in st.session_state:
            parsed = st.session_state["extracted_labs"]
            default_date = date.today()
            if parsed.get("test_date"):
                try:
                    default_date = date.fromisoformat(clean_str(parsed["test_date"]))
                except ValueError:
                    pass

            test_date_input = st.date_input("Ngày xét nghiệm / thực hiện", value=default_date, key="lab_date_input")
            draft_rows = parsed.get("metrics") or []

            summary = summarize_extracted_labs(draft_rows)
            if summary["total"] > 0:
                with st.container(border=True):
                    st.markdown("**📋 Tóm tắt nhanh phiếu vừa đọc**")
                    st.caption(
                        f"Ngày phiếu: **{test_date_input.isoformat()}** · Tổng **{summary['total']}** mục "
                        f"({summary['numeric_count']} chỉ số số, {len(summary['qualitative'])} kết quả định tính)."
                    )
                    for item in draft_rows[:5]:
                        i_name = clean_str(item.get("metric_name"))
                        i_res = clean_str(item.get("result_text")) or clean_str(item.get("metric_value"))
                        i_mean = clean_str(item.get("short_meaning")) or quick_fallback_meaning(i_name, i_res)
                        if i_name:
                            st.caption(f"• **{i_name}** ({i_res}): {i_mean}")
                    if summary["qualitative"]:
                        st.info("Kết quả định tính: " + ", ".join(summary["qualitative"]))
                    if summary["out_of_range"]:
                        st.warning("Ngoài ngưỡng tham chiếu trên phiếu: " + ", ".join(summary["out_of_range"]))

            if not draft_rows:
                draft_rows = [{
                    "metric_name": "",
                    "result_text": "",
                    "metric_value": 0.0,
                    "unit": "",
                    "ref_min": None,
                    "ref_max": None,
                    "short_meaning": "",
                    "action_advice": "",
                }]

            df_draft = pd.DataFrame(draft_rows)
            st.caption("Soát lại rồi bấm Lưu để cập nhật biểu đồ và lịch sử đối chiếu:")
            edited_df = st.data_editor(
                df_draft,
                num_rows="dynamic",
                use_container_width=True,
                key="lab_editor",
            )
            if st.button("💾 Lưu vào hồ sơ xét nghiệm", use_container_width=True):
                rows_to_insert = []
                saved_names = []
                for _, row in edited_df.iterrows():
                    name_val = clean_str(row.get("metric_name"))
                    num_val = safe_float(row.get("metric_value"))
                    res_txt = clean_str(row.get("result_text"))
                    if name_val and num_val is not None:
                        base_unit = clean_str(row.get("unit")) or "-"
                        res_num = safe_float(res_txt)
                        is_same_num = res_num is not None and abs(res_num - num_val) < 1e-9
                        unit_final = (
                            f"{base_unit} ({res_txt})"
                            if res_txt and not is_same_num and res_txt.lower() != str(num_val).lower()
                            else base_unit
                        )
                        m_meaning = clean_str(row.get("short_meaning")) or None
                        m_advice = clean_str(row.get("action_advice")) or None

                        payload = {
                            "user_id": user_id,
                            "test_date": test_date_input.isoformat(),
                            "metric_name": name_val,
                            "metric_value": num_val,
                            "unit": unit_final,
                            "ref_min": safe_float(row.get("ref_min")),
                            "ref_max": safe_float(row.get("ref_max")),
                            "facility_name": facility.strip() or None,
                        }
                        if m_meaning:
                            payload["short_meaning"] = m_meaning
                        if m_advice:
                            payload["action_advice"] = m_advice

                        rows_to_insert.append(payload)
                        saved_names.append(name_val)

                if rows_to_insert:
                    try:
                        supabase.table("lab_results").insert(rows_to_insert).execute()
                    except Exception:
                        slim_rows = [
                            {
                                k: v for k, v in r.items()
                                if k not in ("short_meaning", "action_advice")
                            }
                            for r in rows_to_insert
                        ]
                        supabase.table("lab_results").insert(slim_rows).execute()

                    del st.session_state["extracted_labs"]
                    st.session_state["pending_metric_select"] = saved_names[0]
                    st.session_state["last_saved_lab_banner"] = {
                        "count": len(rows_to_insert),
                        "test_date": test_date_input.isoformat(),
                        "names_preview": ", ".join(saved_names[:3]) + ("..." if len(saved_names) > 3 else ""),
                    }
                    st.rerun()
                else:
                    st.warning("Chưa có dòng hợp lệ (cần có Tên chỉ số và Giá trị số).")

# =========================================================
# TAB 3: NHẮC HẠN GIẤY TỜ & TÁI KHÁM
# =========================================================
with tab3:
    st.markdown("**📄 Nhắc hạn giấy tờ & Tái khám**")

    docs = supabase.table("document_reminders").select("*").order("expiry_date").execute().data or []
    if docs:
        today = date.today()
        for d in docs:
            exp = date.fromisoformat(d["expiry_date"])
            days_left = (exp - today).days
            if days_left < 0:
                badge = f"🔴 Quá hạn {abs(days_left)}d"
            elif days_left <= 30:
                badge = f"🟠 Còn {days_left}d"
            else:
                badge = f"🟢 Còn {days_left}d"

            cat_txt = clean_str(d.get("doc_category")) or "Khác"
            note_txt = clean_str(d.get("note"))
            title_txt = clean_str(d.get("doc_title")) or "Mốc nhắc"

            clinic_txt = ""
            extra_note = note_txt
            if "nơi khám:" in note_txt.lower():
                parts = note_txt.split("·")
                clinic_parts = [p.strip() for p in parts if "nơi khám:" in p.lower()]
                other_parts = [p.strip() for p in parts if "nơi khám:" not in p.lower()]
                if clinic_parts:
                    clinic_txt = clinic_parts[0].split(":", 1)[-1].strip()
                extra_note = " · ".join(other_parts)

            with st.container(border=True):
                st.markdown(f"**{title_txt}**")
                st.caption(f"{badge} · **{d['expiry_date']}** · {cat_txt}")
                if clinic_txt:
                    st.caption(f"🏥 **Nơi tái khám:** {clinic_txt}")
                if extra_note:
                    st.caption(f"📝 {extra_note}")

                b1, b2 = st.columns(2)
                is_re_exam = "tái khám" in title_txt.lower() or cat_txt.lower() == "y tế"
                done_label = "🔄 +30d" if is_re_exam else "✅ Xong"
                if b1.button(done_label, key=f"doc_done_{d['id']}", use_container_width=True):
                    if is_re_exam:
                        next_exp = (max(exp, today) + timedelta(days=30)).isoformat()
                        supabase.table("document_reminders").update({"expiry_date": next_exp}).eq("id", d["id"]).execute()
                    else:
                        supabase.table("document_reminders").delete().eq("id", d["id"]).execute()
                    st.rerun()

                if b2.button("🗑️ Xoá", key=f"doc_del_{d['id']}", use_container_width=True):
                    supabase.table("document_reminders").delete().eq("id", d["id"]).execute()
                    st.rerun()
    else:
        st.info("Chưa có giấy tờ hoặc lịch hẹn nào được lưu.")

    st.divider()
    with st.expander("📸 Thêm giấy tờ / lịch hẹn mới (Tối đa 5 file · Trừ 1 lượt AI)", expanded=(len(docs) == 0)):
        t3_ups = st.file_uploader(
            "Chạm để chụp ảnh hoặc chọn 1–5 file giấy tờ / giấy hẹn",
            type=["png", "jpg", "jpeg", "webp", "pdf"],
            accept_multiple_files=True,
            key="t3_upload",
        )
        render_upload_privacy_note()
        media_t3, preview_imgs_t3, err_t3 = build_media_parts(t3_ups)
        if err_t3:
            st.warning(err_t3)
        for idx, p_img in enumerate(preview_imgs_t3):
            st.image(p_img, caption=f"Ảnh giấy tờ {idx + 1}", use_container_width=True)

        if media_t3 and st.button("✨ Tự đọc tên, nơi khám & ngày hẹn", key="btn_extract_doc", use_container_width=True):
            ok_quota, msg_quota = consume_ai_quota(supabase, profile)
            if not ok_quota:
                st.warning(msg_quota)
            else:
                doc_prompt = """
                Hãy đọc tất cả ảnh/tài liệu giấy tờ, thẻ hoặc giấy hẹn tái khám đính kèm và trả về JSON thuần:
                {
                  "doc_title": "Tên ngắn gọn (vd: Thẻ BHYT, Hộ chiếu, Đăng kiểm xe, Tái khám PK Ghép thận)",
                  "doc_category": "Chọn 1 trong: Y tế, Giấy tờ, Xe & Tài sản, Khác",
                  "clinic_location": "Nơi tái khám / bệnh viện / phòng khám / địa chỉ nếu có, hoặc null",
                  "expiry_date": "YYYY-MM-DD (ngày hết hạn hoặc ngày hẹn, hoặc null nếu không rõ)",
                  "note": "Ghi chú ngắn hữu ích nếu có"
                }
                """
                try:
                    with st.spinner("Đang đọc giấy tờ..."):
                        parsed_doc, _ = call_gemini_json(media_t3, doc_prompt)
                    st.session_state["draft_doc"] = parsed_doc
                    st.success(f"Đã điền gợi ý vào form bên dưới. ({msg_quota})")
                except Exception as e:
                    st.error(f"Không đọc được thông tin giấy tờ: {e}")

        draft_doc = st.session_state.get("draft_doc") or {}
        cat_options = ["Y tế", "Giấy tờ", "Xe & Tài sản", "Khác"]
        default_doc_cat = clean_str(draft_doc.get("doc_category")) or "Y tế"
        if default_doc_cat not in cat_options:
            default_doc_cat = "Y tế"

        default_exp_date = date.today()
        if draft_doc.get("expiry_date"):
            try:
                default_exp_date = date.fromisoformat(clean_str(draft_doc["expiry_date"]))
            except ValueError:
                pass

        with st.form("add_doc_form", clear_on_submit=True):
            doc_title = st.text_input(
                "Tên giấy tờ / lịch khám *",
                value=clean_str(draft_doc.get("doc_title")),
                placeholder="Ví dụ: Tái khám PK Ghép thận / Thẻ BHYT",
            )
            clinic_input = st.text_input(
                "Nơi tái khám / Cơ sở y tế (tuỳ chọn)",
                value=clean_str(draft_doc.get("clinic_location")),
                placeholder="Ví dụ: Khoa Nội thận - BV Chợ Rẫy",
            )
            c1, c2 = st.columns(2)
            doc_category = c1.selectbox("Nhóm", cat_options, index=cat_options.index(default_doc_cat))
            expiry_date = c2.date_input("Ngày hết hạn / ngày hẹn", value=default_exp_date)
            note = st.text_input(
                "Ghi chú (tuỳ chọn)",
                value=clean_str(draft_doc.get("note")),
                placeholder="Ví dụ: Nhịn ăn sáng, thử FK & Creatinine",
            )
            if st.form_submit_button("💾 Lưu mốc nhắc", use_container_width=True):
                if doc_title.strip():
                    note_items = []
                    if clinic_input.strip():
                        note_items.append(f"Nơi khám: {clinic_input.strip()}")
                    if note.strip():
                        note_items.append(note.strip())

                    supabase.table("document_reminders").insert({
                        "user_id": user_id,
                        "doc_title": doc_title.strip(),
                        "doc_category": doc_category,
                        "expiry_date": expiry_date.isoformat(),
                        "note": " · ".join(note_items) if note_items else None,
                    }).execute()
                    if "draft_doc" in st.session_state:
                        del st.session_state["draft_doc"]
                    st.rerun()
                else:
                    st.warning("Vui lòng nhập tên giấy tờ hoặc lịch hẹn.")