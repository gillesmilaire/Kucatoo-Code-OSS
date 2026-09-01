from pathlib import Path
import os
import re

HUB = Path(os.environ.get('HUB_DIR') or r'F:\Kucatoo\Sites\Kucatoo-Code\Kucatoo-Pay\dev\kucatoo-pay')

# ============ mailer.py ============
p = HUB / 'app' / 'mailer.py'
src = p.read_text(encoding='utf-8')

old_render = 'def _render(to_email: str, plan: str, vm_url: str) -> tuple[str, str, str]:'
new_render = '''_BANDWIDTH_LABELS = {
    "small": "Small (10 GB)",
    "medium": "Medium (100 GB)",
    "large": "Large (1 TB)",
}


def _bandwidth_label(bandwidth: str) -> str:
    bw = (bandwidth or "").strip()
    return _BANDWIDTH_LABELS.get(bw.lower(), bw)


def _render(to_email: str, plan: str, vm_url: str,
            display_name: str | None = None,
            bandwidth: str | None = None,
            storage_gb: int | None = None) -> tuple[str, str, str]:'''
assert old_render in src, 'render sig not found'
src = src.replace(old_render, new_render, 1)

old_text = r'''    text = (
        "Thanks for choosing Kucatoo!\n\n"
        f"You subscribed to: {label}\n"'''
new_text = r'''    recap_lines = [f"You subscribed to: {label}"]
    if display_name:
        recap_lines.append(f"Instance name: {display_name}")
    if bandwidth:
        recap_lines.append(f"Bandwidth: {_bandwidth_label(bandwidth)}")
    if storage_gb:
        try:
            gb = int(storage_gb)
        except (TypeError, ValueError):
            gb = 0
        if gb > 0:
            recap_lines.append(f"Extra storage: +{gb} GB")

    text = (
        "Thanks for choosing Kucatoo!\n\n"
        + "\n".join(recap_lines) + "\n"'''
assert old_text in src, 'text block not found'
src = src.replace(old_text, new_text, 1)

old_wc = '    workspace_cell = ('
new_wc = '''    extra_rows = ""
    if display_name:
        extra_rows += (
            '<tr><td style="padding:14px 16px;color:#94a3b8;font-size:13px;">Instance</td>'
            f'<td style="padding:14px 16px;text-align:right;font-weight:600;">{html.escape(display_name)}</td></tr>'
        )
    if bandwidth:
        extra_rows += (
            '<tr><td style="padding:14px 16px;color:#94a3b8;font-size:13px;">Bandwidth</td>'
            f'<td style="padding:14px 16px;text-align:right;font-weight:600;">{html.escape(_bandwidth_label(bandwidth))}</td></tr>'
        )
    if storage_gb:
        try:
            gb2 = int(storage_gb)
        except (TypeError, ValueError):
            gb2 = 0
        if gb2 > 0:
            extra_rows += (
                '<tr><td style="padding:14px 16px;color:#94a3b8;font-size:13px;">Extra storage</td>'
                f'<td style="padding:14px 16px;text-align:right;font-weight:600;">+{gb2} GB</td></tr>'
            )

    workspace_cell = ('''
assert old_wc in src, 'workspace_cell anchor not found'
src = src.replace(old_wc, new_wc, 1)

old_row = '        <tr><td style="padding:14px 16px;color:#94a3b8;font-size:13px;">Workspace</td>'
new_row = '''        {extra_rows}
        <tr><td style="padding:14px 16px;color:#94a3b8;font-size:13px;">Workspace</td>'''
assert old_row in src, 'workspace row not found'
src = src.replace(old_row, new_row, 1)

old_send = '''def send_checkout_confirmation(to_email: str, plan: str = "",
                               vm_url: str = "") -> bool:'''
new_send = '''def send_checkout_confirmation(to_email: str, plan: str = "",
                               vm_url: str = "",
                               display_name: str | None = None,
                               bandwidth: str | None = None,
                               storage_gb: int | None = None) -> bool:'''
assert old_send in src, 'send sig not found'
src = src.replace(old_send, new_send, 1)

old_call = '    subject, text, html_body = _render(to_email, plan, vm_url)'
new_call = '''    subject, text, html_body = _render(
        to_email, plan, vm_url,
        display_name=display_name, bandwidth=bandwidth, storage_gb=storage_gb)'''
assert old_call in src, 'send call not found'
src = src.replace(old_call, new_call, 1)

p.write_text(src, encoding='utf-8')
print('OK: mailer.py patched')

p2 = HUB / 'app' / 'stripe_client.py'
src2 = p2.read_text(encoding='utf-8')
old_cust = '''def find_or_create_customer(email: str) -> str:
    """One Stripe Customer per person across all Kucatoo products (section 4.1)."""
    _configure()
    existing = stripe.Customer.list(email=email, limit=1)
    if existing.data:
        return existing.data[0].id
    return stripe.Customer.create(email=email).id'''
new_cust = '''def find_or_create_customer(email: str) -> str:
    """One Stripe Customer per person across all Kucatoo products (section 4.1).

    Enables Stripe automatic receipts so the customer gets a formal receipt on
    every successful payment (our confirmation email is a welcome / purchase
    recap, not a receipt).
    """
    _configure()
    existing = stripe.Customer.list(email=email, limit=1)
    if existing.data:
        cust = existing.data[0]
        try:
            if not (cust.invoice_settings or {}).get("email_receipts"):
                stripe.Customer.modify(
                    cust.id, invoice_settings={"email_receipts": True})
        except Exception:
            pass
        return cust.id
    return stripe.Customer.create(
        email=email, invoice_settings={"email_receipts": True}).id'''
assert old_cust in src2, 'customer fn not found'
src2 = src2.replace(old_cust, new_cust, 1)
p2.write_text(src2, encoding='utf-8')
print('OK: stripe_client.py patched')

p3 = HUB / 'app' / 'routers' / 'webhooks.py'
src3 = p3.read_text(encoding='utf-8')
old_w = '''                mailer.send_checkout_confirmation(
                    email, plan=metadata.get("plan") or "", vm_url=vm_url or "")'''
new_w = '''                mailer.send_checkout_confirmation(
                    email, plan=metadata.get("plan") or "", vm_url=vm_url or "",
                    display_name=metadata.get("display_name"),
                    bandwidth=metadata.get("bandwidth"),
                    storage_gb=metadata.get("storage_gb"))'''
assert old_w in src3, 'webhook call not found'
src3 = src3.replace(old_w, new_w, 1)
p3.write_text(src3, encoding='utf-8')
print('OK: webhooks.py patched')
print('ALL HUB PATCHES APPLIED')
