from django.utils.html import format_html


def custodian_identity(user):
    username = user.get_username()
    email = (user.email or "").strip() or (username if "@" in username else "")
    name = user.get_full_name().strip() or (username if "@" not in username else "未設定姓名")
    return name, email


def custodian_label(user, *, rich=False):
    name, email = custodian_identity(user)
    if not email:
        return name
    if rich:
        return format_html('{}<small class="custodian-email">({})</small>', name, email)
    return f"{name}({email})"
