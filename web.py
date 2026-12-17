import os
import sqlite3
import io
import urllib.parse
from datetime import datetime, timezone, timedelta
import qrcode
from flask import Flask, request, session, redirect, url_for, send_file, render_template_string

DB_FILE = os.getenv("DB_FILE", "nhext.sqlite")
ADMIN_KEY = os.getenv("ADMIN_KEY", "harshal123")
SECRET_KEY = os.getenv("SECRET_KEY", "harshalnxt-secret-key-2026")

app = Flask(__name__)
app.secret_key = SECRET_KEY


def db():
    con = sqlite3.connect(DB_FILE, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def get_setting(key, default=""):
    con = db()
    try:
        r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r and r["value"] is not None else default
    finally:
        con.close()


def set_setting(key, value):
    con = db()
    try:
        con.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        con.commit()
    finally:
        con.close()


def is_logged_in():
    return session.get("admin_ok") is True


BASE_HTML = """
<!doctype html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Harshalnxt Admin Panel</title>
  <style>
    body { font-family: Arial, sans-serif; background:#0f172a; color:#e2e8f0; margin:0; padding:16px; }
    .nav { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:16px; }
    .nav a, button { background:#2563eb; color:#fff; border:none; padding:8px 14px; border-radius:6px; text-decoration:none; cursor:pointer; font-size:14px; }
    .btn-green { background:#16a34a; } .btn-red { background:#dc2626; } .btn-gray { background:#475569; }
    .card { background:#1e293b; border-radius:10px; padding:14px; margin-bottom:14px; }
    .grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(140px,1fr)); gap:10px; }
    input, textarea { width:100%; padding:8px; margin:4px 0 10px; border-radius:6px; border:1px solid #334155; background:#0f172a; color:#fff; box-sizing:border-box; }
    table { width:100%; border-collapse:collapse; font-size:13px; }
    th, td { border-bottom:1px solid #334155; padding:8px 6px; text-align:left; vertical-align:top; }
    .tag { padding:2px 8px; border-radius:12px; font-size:11px; font-weight:bold; }
    .pending { background:#d97706; } .approved { background:#16a34a; } .rejected { background:#dc2626; }
  </style>
</head>
<body>
  <h2>⚡ Harshalnxt Web Dashboard</h2>
  <div class="nav">
    <a href="/admin">📊 Dashboard</a>
    <a href="/admin/payments">💳 Orders</a>
    <a href="/admin/plans">💎 Plans</a>
    <a href="/admin/qr">📲 QR & Settings</a>
    <a href="/admin/users">👥 Users</a>
    <a href="/admin/logout" class="btn-gray">Logout</a>
  </div>
  {{ content|safe }}
</body>
</html>
"""


@app.route("/health")
def health():
    return "ok", 200


@app.route("/")
def home():
    return redirect("/admin")


@app.route("/admin/login", methods=["GET", "POST"])
def login():
    err = ""
    if request.method == "POST":
        if request.form.get("key", "") == ADMIN_KEY:
            session["admin_ok"] = True
            return redirect("/admin")
        err = "<p style='color:#f87171'>❌ Wrong Admin Key</p>"
    return f"""
    <!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
    <style>body{{font-family:Arial;background:#0f172a;color:#fff;display:flex;justify-content:center;align-items:center;height:100vh;margin:0;}}
    .box{{background:#1e293b;padding:24px;border-radius:12px;width:90%;max-width:340px;}}
    input,button{{width:100%;padding:10px;margin-top:10px;border-radius:6px;border:none;box-sizing:border-box;}}
    button{{background:#2563eb;color:#fff;font-weight:bold;}}</style></head>
    <body><div class="box"><h3>🔐 Admin Login</h3>{err}
    <form method="post"><input type="password" name="key" placeholder="Enter ADMIN_KEY" required>
    <button type="submit">Login</button></form></div></body></html>
    """


@app.route("/admin/logout")
def logout():
    session.clear()
    return redirect("/admin/login")


@app.route("/admin")
def dashboard():
    if not is_logged_in():
        return redirect("/admin/login")
    con = db()
    try:
        users = con.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
        pending = con.execute("SELECT COUNT(*) c FROM payments WHERE status='pending'").fetchone()["c"]
        approved = con.execute("SELECT COUNT(*) c FROM payments WHERE status='approved'").fetchone()["c"]
        revenue = con.execute("SELECT COALESCE(SUM(amount),0) s FROM payments WHERE status='approved'").fetchone()["s"]
        recent = con.execute("SELECT * FROM payments ORDER BY id DESC LIMIT 10").fetchall()
    finally:
        con.close()

    rows = ""
    for r in recent:
        u = f"@{r['username']}" if r["username"] else f"ID:{r['user_id']}"
        rows += f"<tr><td>#{r['id']}</td><td>{u}</td><td>{r['plan_name']}</td><td>₹{r['amount']:g}</td><td><span class='tag {r['status']}'>{r['status'].upper()}</span></td></tr>"

    body = f"""
    <div class="grid">
      <div class="card"><div>👥 Total Users</div><h2>{users}</h2></div>
      <div class="card"><div>⏳ Pending</div><h2>{pending}</h2></div>
      <div class="card"><div>✅ Approved</div><h2>{approved}</h2></div>
      <div class="card"><div>💰 Revenue</div><h2>₹{float(revenue):.2f}</h2></div>
    </div>
    <div class="card">
      <h3>Recent Orders</h3>
      <table><tr><th>ID</th><th>User</th><th>Plan</th><th>Amt</th><th>Status</th></tr>{rows or '<tr><td colspan=5>No orders yet</td></tr>'}</table>
    </div>
    """
    return render_template_string(BASE_HTML, content=body)


@app.route("/admin/payments")
def payments():
    if not is_logged_in():
        return redirect("/admin/login")
    con = db()
    try:
        rows_db = con.execute("SELECT * FROM payments ORDER BY id DESC LIMIT 100").fetchall()
    finally:
        con.close()
    rows = ""
    for r in rows_db:
        u = f"@{r['username']}" if r["username"] else f"ID:{r['user_id']}"
        actions = ""
        if r["status"] == "pending":
            actions = (
                f"<a href='/admin/payment/{r['id']}/approve'><button class='btn-green'>Approve</button></a> "
                f"<a href='/admin/payment/{r['id']}/reject'><button class='btn-red'>Reject</button></a>"
            )
        rows += (
            f"<tr><td>#{r['id']}</td><td>{u}<br><small>{r['user_id']}</small></td>"
            f"<td>{r['plan_name']}</td><td>₹{r['amount']:g}</td><td><code>{r['utr']}</code></td>"
            f"<td><span class='tag {r['status']}'>{r['status'].upper()}</span></td><td>{actions}</td></tr>"
        )
    body = f"<div class='card'><h3>💳 All Orders / Payments</h3><table><tr><th>ID</th><th>User</th><th>Plan</th><th>Amt</th><th>UTR</th><th>Status</th><th>Action</th></tr>{rows or '<tr><td colspan=7>No orders</td></tr>'}</table></div>"
    return render_template_string(BASE_HTML, content=body)


@app.route("/admin/payment/<int:pid>/<action>")
def payment_action(pid, action):
    if not is_logged_in():
        return redirect("/admin/login")
    con = db()
    try:
        p = con.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
        if p and p["status"] == "pending":
            if action == "approve":
                now = datetime.now(timezone.utc)
                new_until = (now + timedelta(days=int(p["validity"] or 36500))).isoformat()
                con.execute("UPDATE payments SET status='approved', approved_at=? WHERE id=?", (now.isoformat(), pid))
                con.execute("UPDATE users SET premium_until=? WHERE id=?", (new_until, p["user_id"]))
            elif action == "reject":
                con.execute("UPDATE payments SET status='rejected', rejection_reason='Rejected from Web Panel' WHERE id=?", (pid,))
            con.commit()
    finally:
        con.close()
    return redirect("/admin/payments")


@app.route("/admin/plans", methods=["GET", "POST"])
def plans():
    if not is_logged_in():
        return redirect("/admin/login")
    con = db()
    if request.method == "POST":
        con.execute(
            "INSERT INTO plans(name, price, validity_days, premium_link, enabled) VALUES(?, ?, 36500, ?, 1)",
            (request.form["name"], float(request.form["price"]), request.form.get("link", "")),
        )
        con.commit()
    all_plans = con.execute("SELECT * FROM plans ORDER BY id ASC").fetchall()
    con.close()

    rows = ""
    for p in all_plans:
        rows += (
            f"<tr><td>#{p['id']}</td><td>{p['name']}</td><td>₹{p['price']:g}</td>"
            f"<td><small>{p['premium_link'] or '-'}</small></td>"
            f"<td>{'ON' if p['enabled'] else 'OFF'}</td>"
            f"<td><a href='/admin/plan/{p['id']}/toggle'><button class='btn-gray'>Toggle</button></a> "
            f"<a href='/admin/plan/{p['id']}/delete'><button class='btn-red'>Delete</button></a></td></tr>"
        )

    body = f"""
    <div class="card">
      <h3>➕ Add New Plan</h3>
      <form method="post">
        <label>Plan Name</label><input name="name" placeholder="VIP Pack — ₹99" required>
        <label>Price (₹)</label><input name="price" type="number" step="0.01" required>
        <label>Channel / Group Link</label><input name="link" placeholder="https://t.me/+...">
        <button type="submit" class="btn-green">Add Plan</button>
      </form>
    </div>
    <div class="card">
      <h3>💎 Existing Plans</h3>
      <table><tr><th>ID</th><th>Name</th><th>Price</th><th>Link</th><th>Status</th><th>Action</th></tr>{rows}</table>
    </div>
    """
    return render_template_string(BASE_HTML, content=body)


@app.route("/admin/plan/<int:pid>/<action>")
def plan_action(pid, action):
    if not is_logged_in():
        return redirect("/admin/login")
    con = db()
    if action == "toggle":
        con.execute("UPDATE plans SET enabled = CASE WHEN enabled=1 THEN 0 ELSE 1 END WHERE id=?", (pid,))
    elif action == "delete":
        con.execute("DELETE FROM plans WHERE id=?", (pid,))
    con.commit()
    con.close()
    return redirect("/admin/plans")


@app.route("/admin/qr", methods=["GET", "POST"])
def qr_settings():
    if not is_logged_in():
        return redirect("/admin/login")
    saved = ""
    if request.method == "POST":
        for k in ("upi_id", "support_id", "proof_channel", "welcome_text", "howtobuy_msg"):
            if k in request.form:
                set_setting(k, request.form[k].strip())
        saved = "<p style='color:#4ade80'>✅ Saved! Bot aur QR ab updated settings use karenge.</p>"

    upi = get_setting("upi_id", "")
    support = get_setting("support_id", "")
    proof = get_setting("proof_channel", "")
    welcome = get_setting("welcome_text", "")
    howto = get_setting("howtobuy_msg", "")

    body = f"""
    <div class="card">
      <h3>📲 QR Code & Bot Settings</h3>{saved}
      <form method="post">
        <label>UPI ID (for QR payments)</label><input name="upi_id" value="{upi}" required>
        <label>Support Username / Link</label><input name="support_id" value="{support}">
        <label>Proof Channel Link</label><input name="proof_channel" value="{proof}">
        <label>Welcome Text</label><textarea name="welcome_text" rows="5">{welcome}</textarea>
        <label>How to Buy Text</label><textarea name="howtobuy_msg" rows="4">{howto}</textarea>
        <button type="submit" class="btn-green">Save Settings</button>
      </form>
    </div>
    <div class="card">
      <h3>Live UPI QR Preview (₹100 Test)</h3>
      <img src="/admin/qr-preview.png" style="width:200px;background:#fff;padding:8px;border-radius:8px;">
    </div>
    """
    return render_template_string(BASE_HTML, content=body)


@app.route("/admin/qr-preview.png")
def qr_preview():
    if not is_logged_in():
        return redirect("/admin/login")
    upi = get_setting("upi_id", "test@upi")
    uri = "upi://pay?" + urllib.parse.urlencode({"pa": upi, "pn": "Premium", "am": "100", "cu": "INR"})
    img = io.BytesIO()
    qrcode.make(uri).save(img, format="PNG")
    img.seek(0)
    return send_file(img, mimetype="image/png")


@app.route("/admin/users")
def users():
    if not is_logged_in():
        return redirect("/admin/login")
    con = db()
    rows_db = con.execute("SELECT * FROM users ORDER BY registered_at DESC LIMIT 100").fetchall()
    con.close()
    rows = ""
    for r in rows_db:
        rows += f"<tr><td>{r['id']}</td><td>@{r['username'] or '-'}</td><td>{r['first_name']}</td><td>{r['status']}</td><td>{r['premium_until'] or '-'}</td></tr>"
    body = f"<div class='card'><h3>👥 Users</h3><table><tr><th>ID</th><th>Username</th><th>Name</th><th>Status</th><th>Premium Until</th></tr>{rows}</table></div>"
    return render_template_string(BASE_HTML, content=body)


def start_web_server():
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    start_web_server()
