from datetime import datetime, timezone
from typing import Callable, Optional

import streamlit as st


def render_privacy_section(
    app_name: str = "Sức khoẻ và giấy tờ",
    contact_info: str = "Nhắn trực tiếp cho người phát triển ứng dụng nếu cần hỗ trợ hoặc góp ý về quyền riêng tư.",
    session_key: str = "da_xac_nhan_quyen_rieng_tu",
    on_confirm_change: Optional[Callable[[bool], None]] = None,
) -> bool:
    """Hiển thị mục Quyền riêng tư & Lưu ý dữ liệu kèm hộp xác nhận đã đọc."""
    if session_key not in st.session_state:
        st.session_state[session_key] = False

    with st.container(border=True):
        st.markdown("### Quyền riêng tư & Lưu ý dữ liệu")
        st.caption(
            f"**{app_name}** là tiện ích cá nhân hỗ trợ theo dõi lịch uống thuốc, "
            "đối chiếu chỉ số xét nghiệm, lưu giấy tờ và nhắc lịch hẹn hằng ngày."
        )

        st.info(
            "Đây là ứng dụng web cá nhân đang tiếp tục hoàn thiện, **không phải hệ thống y tế bệnh viện** "
            "và **không thay thế hồ sơ bệnh án, đơn thuốc hay chỉ định của bác sĩ**.",
            icon="ℹ️",
        )

        col1, col2 = st.columns(2, gap="medium")

        with col1:
            st.markdown("#### 1. Dữ liệu lưu & mục đích")
            st.markdown(
                "- **Tài khoản:** Email & thông tin xác thực để tách không gian riêng của từng người.\n"
                "- **Dữ liệu theo dõi:** Lịch thuốc, tick cữ, chỉ số xét nghiệm và mốc nhắc lịch khám/giấy tờ.\n"
                "- **Mục đích:** Chỉ phục vụ bạn tự theo dõi và đối chiếu; **không dùng cho quảng cáo hay chia sẻ thương mại**."
            )

        with col2:
            st.markdown("#### 2. Lưu trữ & an toàn")
            st.markdown(
                "- Truyền tải qua kết nối mã hóa **HTTPS**, phân tách theo từng tài khoản đăng nhập.\n"
                "- Nên dùng **mật khẩu riêng** (không trùng với mật khẩu email chính hay ngân hàng).\n"
                "- Không bắt buộc nhập thông tin định danh dư thừa; bạn có thể che/cắt thông tin nhạy cảm trên ảnh trước khi tải lên."
            )

        st.markdown("#### 3. Chủ động kiểm soát dữ liệu & liên hệ")
        st.markdown(
            "- Bạn có thể tự chỉnh sửa hoặc xóa các mục đã lưu ngay trong ứng dụng.\n"
            f"- {contact_info}"
        )

        st.divider()

        checked = st.checkbox(
            "Tôi đã đọc và hiểu rõ lưu ý về quyền riêng tư cũng như phạm vi sử dụng của ứng dụng.",
            value=bool(st.session_state[session_key]),
            key=f"{session_key}_checkbox",
        )

        if checked != st.session_state[session_key]:
            st.session_state[session_key] = checked
            if on_confirm_change is not None:
                on_confirm_change(checked)

        if checked:
            st.success("Đã ghi nhận xác nhận của bạn.")
        else:
            st.caption("Tích chọn ô xác nhận ở trên nếu bạn cần đánh dấu đã đọc.")

    return bool(checked)


def render_upload_privacy_note() -> None:
    """Hiển thị lưu ý ngắn ngay tại khu vực chụp hoặc tải ảnh/tài liệu."""
    st.caption(
        "Lưu ý khi tải file/ảnh: Bạn có thể che hoặc cắt bớt thông tin cá nhân nhạy cảm (như họ tên đầy đủ, "
        "số CCCD, địa chỉ) trước khi tải lên, và luôn giữ hồ sơ gốc hoặc dữ liệu trên app bệnh viện làm chuẩn."
    )


def delete_all_user_records(sb, target_user_id: str) -> None:
    """Xóa toàn bộ bản ghi thuộc đúng target_user_id trên các bảng dữ liệu."""
    clean_uid = (target_user_id or "").strip()
    if not clean_uid:
        raise ValueError("Thiếu mã người dùng hợp lệ.")

    for table_name in ("medication_logs", "lab_results", "document_reminders"):
        sb.table(table_name).delete().eq("user_id", clean_uid).execute()


def render_delete_data_section(
    user_id: Optional[str],
    delete_user_data_callback: Optional[Callable[[str], None]] = None,
    confirm_phrase: str = "XOA DU LIEU",
) -> None:
    """Hiển thị khối xóa toàn bộ dữ liệu cá nhân với xác nhận 2 bước."""
    with st.container(border=True):
        st.markdown("### Xóa toàn bộ dữ liệu cá nhân")
        st.warning(
            "Hành động này sẽ xóa toàn bộ lịch thuốc, kết quả xét nghiệm và mốc nhắc lịch khám/giấy tờ thuộc tài khoản hiện tại.",
            icon="⚠️",
        )

        if not user_id:
            st.info("Vui lòng đăng nhập tài khoản để thực hiện chức năng xóa dữ liệu.")
            return

        step1_ok = st.checkbox(
            "Tôi hiểu dữ liệu đã xóa sẽ không thể khôi phục tự động trên ứng dụng.",
            key="confirm_delete_step_1",
        )
        typed_text = st.text_input(
            f'Nhập chính xác cụm từ "{confirm_phrase}" để xác nhận:',
            key="confirm_delete_phrase_input",
        )

        can_delete = step1_ok and (typed_text.strip() == confirm_phrase)

        if st.button(
            "Xóa toàn bộ dữ liệu của tôi",
            type="secondary",
            disabled=not can_delete,
            key="btn_execute_delete_user_data",
        ):
            if delete_user_data_callback is None:
                st.error("Chức năng xóa dữ liệu chưa được kết nối.")
            else:
                try:
                    delete_user_data_callback(user_id)
                    st.session_state["delete_completed_at"] = datetime.now(timezone.utc).isoformat()
                    st.success("Đã xóa toàn bộ dữ liệu của tài khoản hiện tại.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Không thể xóa dữ liệu lúc này: {exc}")