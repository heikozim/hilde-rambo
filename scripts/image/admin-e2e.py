# Part of rambo.
#
# SPDX-FileCopyrightText: 2026 Heiko Zimmermann
# SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
#
# The administration at /admin end to end against a rambo serving over
# HTTP, a browser played with http.client.  alice (a root account with a
# second factor) gets 403 while she lacks the role rambo-admin, the command
# line grants it, and she then adds dora, whose one-time password is shown
# once; dora signs in with it, must set her own password and a second
# factor, and gets 403 on /admin.  alice gives dora a new one-time
# password, which ends dora's session and forces another change; she locks
# and unlocks dora, resets her second factor, grants and revokes a role
# from the lists, is refused for a root account and her own, and runs into
# the limit.  The rows of the audit table are read at the end: each change
# is there, no one-time password is.
# Every check prints step=<name> rc=<got> want=<wanted>; the last line
# counts them, and the exit status is 0 only when all are as wanted.
#
#     python3 -I admin-e2e.py PORT EXPECTED.JSON ALICE-PASSWORD RAMBO DB
import base64
import hashlib
import hmac
import html
import http.client
import json
import re
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.parse

port, expected_path, alice_password, rambo, db_path = sys.argv[1:6]
expected = json.load(open(expected_path))
good = 0
bad = 0


def check(name, got, want):
    global good, bad
    print("step=%s rc=%s want=%s" % (name, got, want))
    if str(got) == str(want):
        good += 1
    else:
        bad += 1


class Browser:
    def __init__(self):
        self.jar = {}

    def send(self, verb, path, form=None):
        conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=30)
        headers = {}
        if self.jar:
            headers["Cookie"] = "; ".join("%s=%s" % kv for kv in self.jar.items())
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(verb, path, body=body, headers=headers)
        r = conn.getresponse()
        text = r.read().decode("utf-8", "replace")
        for name, value in r.getheaders():
            if name.lower() != "set-cookie":
                continue
            pair = value.split(";", 1)[0]
            cname, _, cvalue = pair.partition("=")
            if "max-age=0" in value.lower() or cvalue == "":
                self.jar.pop(cname, None)
            else:
                self.jar[cname] = cvalue
        conn.close()
        return r.status, r.getheader("Location", ""), text


def attribute(page, name):
    m = re.search(r'%s="([^"]*)"' % re.escape(name), page)
    return m.group(1) if m else ""


def csrf_of(page, action):
    m = re.search(r'action="%s"[^>]*>\s*<input type="hidden" name="csrf" value="([^"]*)"' % re.escape(action), page)
    return html.unescape(m.group(1)) if m else ""


def hidden(page, name):
    m = re.search(r'name="%s" value="([^"]*)"' % re.escape(name), page)
    return html.unescape(m.group(1)) if m else ""


def solve(token, bits):
    n = 0
    while True:
        digest = hashlib.sha256(("%s:%d" % (token, n)).encode()).digest()
        zeros = 0
        for b in digest:
            if b == 0:
                zeros += 8
                continue
            zeros += 8 - b.bit_length()
            break
        if zeros >= bits:
            return str(n)
        n += 1


def code_at(secret, at):
    raw = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    mac = hmac.new(raw, struct.pack(">Q", at // 30), hashlib.sha1).digest()
    o = mac[-1] & 15
    return "%06d" % ((struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 1000000)


spent = {}


def fresh_code(secret):
    # A code counts once per account, and none of an earlier step after it.
    after = spent.get(secret, 0)
    while int(time.time()) // 30 <= after:
        time.sleep(1)
    now = int(time.time())
    spent[secret] = now // 30
    return code_at(secret, now)


def sign_in(browser, email, password, code=""):
    status, location, _ = browser.send("GET", "/login")
    req = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query).get("req", [""])[0]
    status, _, page = browser.send("GET", "/login?req=" + urllib.parse.quote(req))
    nonce = solve(attribute(page, "data-pow-token"), int(attribute(page, "data-pow-bits")))
    return browser.send("POST", "/login", {
        "req": req, "pow": attribute(page, "data-pow-token"), "pow_nonce": nonce,
        "email": email, "password": password, "code": code})


def set_password(browser, location, password):
    status, _, page = browser.send("GET", location)
    return browser.send("POST", "/login/password", {
        "req": hidden(page, "req"), "step": hidden(page, "step"), "password": password, "password2": password})


def set_totp(browser, location):
    status, _, page = browser.send("GET", location)
    m = re.search(r'<p class="secret"><code>([^<]*)</code>', page)
    secret = html.unescape(m.group(1)).replace(" ", "") if m else ""
    status, location, _ = browser.send("POST", "/login/totp", {
        "req": hidden(page, "req"), "step": hidden(page, "step"), "code": fresh_code(secret)})
    return status, location, secret


def secret_of(page):
    m = re.search(r'<code id="secret">([^<]*)</code>', page)
    return html.unescape(m.group(1)) if m else ""


alice_secret = expected["alice_totp_secret"]
# The run before this one spent alice's code of this time step.
spent[alice_secret] = int(time.time()) // 30
anonymous = Browser()
status, location, _ = anonymous.send("GET", "/admin")
print("anonymous GET /admin: %d %s" % (status, location))
check("admin-anonymous-to-sign-in", 1 if status in (302, 303) else 0, 1)
status, _, _ = anonymous.send("POST", "/admin/add", {"csrf": "x", "email": "x@example.org"})
check("admin-anonymous-post", status, 403)

alice = Browser()
status, _, _ = sign_in(alice, expected["alice_email"], alice_password, fresh_code(alice_secret))
check("alice-login", status, 302)
status, _, _ = alice.send("GET", "/admin")
check("admin-without-role", status, 403)
status, _, page = alice.send("GET", "/")
check("home-without-admin-link", 1 if 'href="/admin"' in page else 0, 0)

# The menu of the head: the name of the account, its address in the menu,
# the account and the sign-out there; the row below holds the apps, and
# the administration for an account that holds its role.
def head_name(page):
    m = re.search(r'<span class="user-name">([^<]*)</span>', page)
    return html.unescape(m.group(1)) if m else None


def row_of(page):
    m = re.search(r'<nav class="menu"[^>]*>([\s\S]*?)</nav>', page)
    return m.group(1) if m else ""


def db_name(email, name=None):
    conn = sqlite3.connect(db_path)
    if name is not None:
        conn.execute("update accounts set name = ? where email = ?", (name, email))
        conn.commit()
    got = conn.execute("select name from accounts where email = ?", (email,)).fetchone()
    conn.close()
    return got[0] if got else None


alice_name = db_name(expected["alice_email"])
check("fixture-alice-has-name", 1 if alice_name and alice_name.strip() else 0, 1)
check("head-name", 1 if head_name(page) == alice_name else 0, 1)
check("head-mail", 1 if '<p class="user-mail">%s</p>' % html.escape(expected["alice_email"]) in page else 0, 1)
check("head-account", 1 if re.search(r'<div class="user-menu">[\s\S]*href="/account"[\s\S]*action="/logout"[\s\S]*</details>', page) else 0, 1)
check("head-no-ids", 1 if (expected["alice_id"] in page or expected["bob_id"] in page or expected["carol_id"] in page) else 0, 0)
check("row-only-apps", 1 if ('href="/"' in row_of(page) and "/account" not in row_of(page)
                              and "/logout" not in row_of(page)) else 0, 1)
check("row-control", 1 if row_of(page) else 0, 1)
db_name(expected["alice_email"], "")
status, _, page = alice.send("GET", "/")
check("head-empty-name-status", status, 200)
check("head-empty-name-is-mail", 1 if head_name(page) == expected["alice_email"] else 0, 1)
db_name(expected["alice_email"], alice_name)
status, _, page = alice.send("GET", "/account")
check("head-name-again", 1 if head_name(page) == alice_name else 0, 1)
# A tile only for an app the account holds a role in: alice holds two in
# lucy, which the portal lists; dora, made on the page, holds none.
status, _, home = alice.send("GET", "/")
check("tile-of-a-role", home.count('class="tile"'), 1)
check("row-no-admin-without-role", 1 if "/admin" in row_of(home) else 0, 0)

granted = subprocess.run([rambo, "role", "grant", expected["alice_email"], "rambo", "rambo-admin"],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True)
print(granted.stdout + granted.stderr)
check("grant-rambo-admin", granted.returncode, 0)

status, _, page = alice.send("GET", "/admin")
check("admin-page", status, 200)
status, _, home = alice.send("GET", "/")
check("head-admin-with-role", 1 if re.search(r'<div class="user-menu">[\s\S]*href="/admin"[\s\S]*</details>', home) else 0, 1)
# The administration stands in the row too, beside the apps, for the role.
check("row-with-admin", 1 if 'href="/admin"' in row_of(home) else 0, 1)
check("admin-page-no-ids", 1 if (expected["alice_id"] in page or expected["bob_id"] in page
                                  or expected["carol_id"] in page) else 0, 0)
check("admin-page-shows-email", 1 if expected["alice_email"] in page else 0, 1)
# A sign-in with password and code is a proof of the last minutes.
check("admin-stepped-up-by-sign-in", 1 if 'class="info">' in page and 'class="when"' in page else 0, 1)
# The list comes first: the search, a button for a new account, and no form
# before an account is picked.
check("admin-list-first", 1 if ('class="account-list"' in page and 'href="/admin?new=1"' in page
                                 and 'action="/admin/add"' not in page and 'action="/admin/password"' not in page) else 0, 1)
ALICE = "/admin?account=" + urllib.parse.quote(expected["alice_email"], safe="")
DORA = "/admin?account=dora%40example.org"
status, _, page = alice.send("GET", ALICE)
check("admin-own-detail", status, 200)
check("admin-own-detail-marked", 1 if 'aria-current="true"' in page else 0, 1)
check("admin-own-row-has-no-form", 1 if re.search(r'name="email" value="%s"' % re.escape(expected["alice_email"]), page) else 0, 0)
# alice is root and this is her own account: each note a paragraph of its own
check("admin-own-detail-notes-apart", len(re.findall(r'<p class="note">', page)), 2)

status, _, page = alice.send("GET", "/admin?new=1")
check("add-form", 1 if (status == 200 and 'action="/admin/add"' in page) else 0, 1)
add = csrf_of(page, "/admin/add")
offered = [html.unescape(v) for v in re.findall(r'<input type="checkbox" name="pair" value="([^"]*)">', page)]
check("add-form-offers-roles", 1 if offered else 0, 1)
check("add-form-without-rambo", 1 if any(p.startswith("rambo ") for p in offered) else 0, 0)
status, _, _ = alice.send("POST", "/admin/add", {"csrf": "forged", "email": "dora@example.org", "name": "Dora Test"})
check("add-forged-token", status, 403)
status, _, page = alice.send("POST", "/admin/add", {"csrf": add, "email": "dora@example.org", "name": "Dora Test"})
check("add", status, 200)
first = secret_of(page)
check("add-shows-one-time-password", 1 if len(first) >= 12 else 0, 1)
# The text to send names the sign-in, the address and the password, in
# German and in English, and the page names no ID.
de = re.search(r'<textarea id="message-de"[^>]*>([\s\S]*?)</textarea>', page)
en = re.search(r'<textarea id="message-en"[^>]*>([\s\S]*?)</textarea>', page)
check("add-message-de", 1 if (de and first in html.unescape(de.group(1)) and "dora@example.org" in de.group(1)
                              and "Einmalpasswort" in de.group(1)) else 0, 1)
check("add-message-en", 1 if (en and first in html.unescape(en.group(1)) and "One-time password" in en.group(1)) else 0, 1)
check("add-message-issuer", 1 if (en and re.search(r"Sign in: https?://", en.group(1))) else 0, 1)
check("add-copy-script", 1 if '<script src="/static/manage.js"></script>' in page else 0, 1)
check("add-page-no-ids", 1 if (expected["alice_id"] in page or expected["bob_id"] in page) else 0, 0)
status, _, page = alice.send("POST", "/admin/add", {"csrf": add, "email": "dora@example.org", "name": "Dora again"})
check("add-twice", status, 400)
# A new account with a role picked in the form holds it at once.
if offered:
    status, _, page = alice.send("POST", "/admin/add", [("csrf", add), ("email", "erin@example.org"), ("name", "Erin Test"),
                                                        ("pair", offered[0])])
    check("add-with-role", status, 200)
    client0, role0 = offered[0].split(" ", 1)
    status, _, page = alice.send("GET", "/admin?account=erin%40example.org")
    check("add-with-role-shown", 1 if re.search(r'name="email" value="erin@example.org">\s*<input type="hidden" name="client" value="%s">'
                                                % re.escape(client0), page) else 0, 1)
    status, _, page = alice.send("POST", "/admin/add", [("csrf", add), ("email", "fred@example.org"), ("name", ""),
                                                        ("pair", "rambo rambo-admin")])
    check("add-with-unlisted-role", status, 200)
    status, _, page = alice.send("GET", "/admin?account=fred%40example.org")
    check("add-unlisted-role-not-granted", 1 if 'name="client" value="rambo"' in page else 0, 0)

# The search: by name, case ignored, and by address; none matches.
status, _, page = alice.send("GET", "/admin?q=dora+TEST")
check("search-by-name", 1 if ('<span class="count">1</span>' in page and "dora@example.org" in page) else 0, 1)
status, _, page = alice.send("GET", "/admin?q=erin%40example")
check("search-by-mail", 1 if '<span class="count">1</span>' in page else 0, 1)
status, _, page = alice.send("GET", "/admin?q=nobody-at-all")
check("search-none", 1 if '<span class="count">0</span>' in page else 0, 1)

status, _, page = alice.send("GET", DORA)
check("detail-dora", 1 if (status == 200 and 'class="admin-split picked"' in page) else 0, 1)
m = re.search(r'action="(/admin/stepup\?account=[^"]*)"', page)
stepup_action = html.unescape(m.group(1)) if m else "/admin/stepup"
stepup = csrf_of(page, m.group(1) if m else "/admin/stepup")
check("stepup-form-in-detail", 1 if stepup else 0, 1)
status, _, _ = alice.send("POST", stepup_action, {"csrf": stepup, "old": "a wrong password, long enough", "code": "000000"})
check("stepup-wrong-password", status, 400)
status, location, _ = alice.send("POST", stepup_action, {"csrf": stepup, "old": alice_password, "code": fresh_code(alice_secret)})
check("stepup", status, 303)
check("stepup-location", 1 if location.startswith("/admin?done=stepup&account=dora") else 0, 1)
print("stepup location: %s" % location)
dora = Browser()
status, location, _ = sign_in(dora, "dora@example.org", first)
check("dora-one-time-login", status, 303)
check("dora-must-change", 1 if location.startswith("/login/password") else 0, 1)
status, location, _ = set_password(dora, location, "the own password of dora, long")
check("dora-password-set", status, 303)
check("dora-owes-totp", 1 if location.startswith("/login/totp") else 0, 1)
status, location, dora_secret = set_totp(dora, location)
check("dora-totp-set", status, 302)
status, _, _ = dora.send("GET", "/account")
check("dora-account", status, 200)
status, _, page = dora.send("GET", "/")
check("dora-head-name", 1 if head_name(page) == "Dora Test" else 0, 1)
check("dora-head-no-admin", 1 if 'href="/admin"' in page else 0, 0)
check("dora-no-tile-without-role", page.count('class="tile"'), 0)
status, _, _ = dora.send("GET", "/admin")
check("dora-admin-forbidden", status, 403)
status, _, _ = dora.send("POST", "/admin/lock", {"csrf": "x", "email": expected["alice_email"], "confirm": "yes"})
check("dora-post-forbidden", status, 403)

status, _, page = alice.send("GET", "/admin")
check("admin-lists-dora", 1 if ("dora@example.org" in page and "Dora Test" in page) else 0, 1)
status, _, page = alice.send("GET", DORA)
reset = csrf_of(page, "/admin/password")
status, _, page = alice.send("POST", "/admin/password", {"csrf": reset, "email": "dora@example.org"})
check("reset-asks-first", 1 if (status == 200 and 'id="confirm"' in page and 'name="confirm" value="yes"' in page) else 0, 1)
status, _, page = alice.send("POST", "/admin/password", {"csrf": reset, "email": "dora@example.org", "confirm": "yes"})
check("reset-password", status, 200)
second = secret_of(page)
check("reset-shows-one-time-password", 1 if (len(second) >= 12 and second != first) else 0, 1)
status, _, _ = dora.send("GET", "/account")
check("reset-ends-dora-session", 1 if status != 200 else 0, 1)
status, _, _ = sign_in(Browser(), "dora@example.org", "the own password of dora, long", fresh_code(dora_secret))
check("reset-old-password-refused", status, 401)
dora = Browser()
status, location, _ = sign_in(dora, "dora@example.org", second, fresh_code(dora_secret))
check("reset-one-time-login", status, 303)
check("reset-must-change", 1 if location.startswith("/login/password") else 0, 1)
status, location, _ = set_password(dora, location, "the second password of dora, long")
check("reset-password-changed", status, 302)
status, _, _ = dora.send("GET", "/account")
check("reset-dora-signed-in", status, 200)

status, _, page = alice.send("GET", DORA)
lock = csrf_of(page, "/admin/lock")
status, _, page = alice.send("POST", "/admin/lock", {"csrf": lock, "email": "dora@example.org"})
check("lock-asks-first", 1 if 'id="confirm"' in page else 0, 1)
status, location, _ = alice.send("POST", "/admin/lock", {"csrf": lock, "email": "dora@example.org", "confirm": "yes"})
check("lock", status, 303)
status, _, _ = sign_in(Browser(), "dora@example.org", "the second password of dora, long", fresh_code(dora_secret))
check("locked-login-refused", status, 401)
status, _, page = alice.send("GET", DORA)
unlock = csrf_of(page, "/admin/unlock")
status, _, _ = alice.send("POST", "/admin/unlock", {"csrf": unlock, "email": "dora@example.org"})
check("unlock", status, 303)

status, _, page = alice.send("GET", DORA)
second_reset = csrf_of(page, "/admin/second")
status, _, _ = alice.send("POST", "/admin/second", {"csrf": second_reset, "email": "dora@example.org", "confirm": "yes"})
check("reset-second", status, 303)
status, location, _ = sign_in(Browser(), "dora@example.org", "the second password of dora, long")
check("reset-second-login-owes-totp", 1 if (status == 303 and location.startswith("/login/totp")) else 0, 1)

status, _, page = alice.send("GET", DORA)
name = csrf_of(page, "/admin/name")
status, _, _ = alice.send("POST", "/admin/name", {"csrf": name, "email": "dora@example.org", "name": "Dora Renamed"})
check("rename", status, 303)
pairs = re.findall(r'<option value="([^"]*)">', re.search(r'<select name="pair"[\s\S]*?</select>', page).group(0)) \
    if '<select name="pair"' in page else []
check("grant-list-has-roles", 1 if pairs else 0, 1)
check("grant-list-without-rambo", 1 if any(p.startswith("rambo ") for p in pairs) else 0, 0)
if pairs:
    pair = html.unescape(pairs[0])
    client, role = pair.split(" ", 1)
    status, _, _ = alice.send("POST", "/admin/grant", {"csrf": csrf_of(page, "/admin/grant"), "email": "dora@example.org", "pair": pair})
    check("grant", status, 303)
    status, _, _ = alice.send("POST", "/admin/grant", {"csrf": csrf_of(page, "/admin/grant"), "email": "dora@example.org",
                                                       "pair": "rambo rambo-admin"})
    check("grant-unlisted-refused", status, 400)
    status, _, page = alice.send("GET", DORA)
    check("grant-shown", 1 if re.search(r'name="email" value="dora@example.org">\s*<input type="hidden" name="client" value="%s">'
                                        % re.escape(client), page) else 0, 1)
    revoke = csrf_of(page, "/admin/revoke")
    status, _, page = alice.send("POST", "/admin/revoke", {"csrf": revoke, "email": "dora@example.org", "client": client, "role": role})
    check("revoke-asks-first", 1 if 'id="confirm"' in page else 0, 1)
    status, _, _ = alice.send("POST", "/admin/revoke", {"csrf": revoke, "email": "dora@example.org", "client": client,
                                                        "role": role, "confirm": "yes"})
    check("revoke", status, 303)
    status, _, _ = alice.send("POST", "/admin/revoke", {"csrf": revoke, "email": expected["alice_email"], "client": "rambo",
                                                        "role": "rambo-admin", "confirm": "yes"})
    check("revoke-own-refused", status, 403)

status, _, _ = alice.send("POST", "/admin/password", {"csrf": reset, "email": expected["alice_email"], "confirm": "yes"})
check("own-account-refused", status, 403)
bob = [line.split()[1] for line in subprocess.run([rambo, "account", "list"], stdin=subprocess.DEVNULL, capture_output=True,
                                                   text=True).stdout.splitlines()[1:] if line.split() and line.split()[0] == expected["bob_id"]]
status, _, _ = alice.send("POST", "/admin/lock", {"csrf": lock, "email": bob[0] if bob else "", "confirm": "yes"})
check("root-account-refused", status, 403)
status, _, _ = alice.send("POST", "/admin/unlock", {"csrf": unlock, "email": "nobody@example.org"})
check("unknown-account", status, 404)

# The limit: 30 changes in ten minutes per account, then 429.
limited = 0
for n in range(40):
    status, _, _ = alice.send("POST", "/admin/unlock", {"csrf": unlock, "email": "nobody@example.org"})
    if status == 429:
        limited = 1
        break
check("limit", limited, 1)

conn = sqlite3.connect(db_path)
rows = conn.execute("select actor, action, target, failed, reason, addr from rambo_admin_audit").fetchall()
conn.close()
actions = {(r[1], r[3]) for r in rows}
for action in ("admin.stepup", "admin.add", "admin.password", "admin.lock", "admin.unlock", "admin.second", "admin.name"):
    check("audit-" + action, 1 if (action, 0) in actions else 0, 1)
check("audit-role-refused", 1 if any(r[3] == 1 and r[4] == "no role" for r in rows) else 0, 1)
check("audit-throttled", 1 if any(r[4] == "throttled" for r in rows) else 0, 1)
check("audit-has-address", 1 if all(r[5] for r in rows) else 0, 1)
text = repr(rows)
check("audit-no-password", 1 if (first in text or second in text or "dora, long" in text) else 0, 0)
check("audit-actor-is-alice", 1 if any(r[0] == expected["alice_id"] and r[1] == "admin.add" for r in rows) else 0, 1)
print("audit rows: %d" % len(rows))
print("admin-e2e: %d as wanted, %d not" % (good, bad))
sys.exit(0 if bad == 0 else 1)
