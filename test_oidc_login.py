# -*- coding: utf-8 -*-
"""Study3D ID（OIDC）登录桥接回归测试（临时库，不访问真实 auth.study3d.com）。

覆盖：PKCE/state/nonce、ID Token 验签、新用户建号与管理员角色、一次性交接码换 token、
重放拒绝、state 校验失败、已有邮箱冲突（默认不自动认领）、显式 OIDC_AUTO_LINK_EMAIL
迁移开关、禁用账号拒绝。
"""
import base64
import hashlib
import json
import os
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

_TMP = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP.close()
os.environ["QUANTWEB_DB"] = _TMP.name
os.environ["OIDC_ISSUER"] = "http://oidc.test"
os.environ["OIDC_CLIENT_ID"] = "quant-web-test"
os.environ["OIDC_CLIENT_SECRET"] = "quant-secret-test"
os.environ["OIDC_REDIRECT_URI"] = "http://testserver/api/auth/oidc/callback"
os.environ["OIDC_SCOPE"] = "openid profile email roles"
os.environ["OIDC_COOKIE_SECURE"] = "0"
os.environ["OIDC_AUTO_LINK_EMAIL"] = "0"

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import app as appmod
import db as dbmod
import oidc
from db import OidcAuthState, OidcIdentity, OidcLoginCode, User

ok = fail = 0


def check(cond, msg):
    global ok, fail
    if cond:
        ok += 1
        print("  [ok]", msg)
    else:
        fail += 1
        print("  [FAIL]", msg)


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_KEY = PRIVATE_KEY.public_key()
JWK = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(PUBLIC_KEY))
JWK.update({"kid": "test-kid", "use": "sig", "alg": "RS256"})

IDENTITY = {
    "sub": "usr_sso_admin",
    "email": "sso-admin@example.com",
    "email_verified": True,
    "name": "SSO Admin",
    "preferred_username": "ssoadmin",
    "roles": ["user", "admin"],
    "bad_nonce": False,
}
REQUEST = {"challenge": "", "nonce": "", "calls": 0}


def make_id_token() -> str:
    now = int(time.time())
    claims = {
        "iss": "http://oidc.test",
        "sub": IDENTITY["sub"],
        "aud": "quant-web-test",
        "iat": now,
        "exp": now + 300,
        "auth_time": now,
        "nonce": ("wrong-" if IDENTITY["bad_nonce"] else "") + REQUEST["nonce"],
        "token_use": "id",
        "email": IDENTITY["email"],
        "email_verified": IDENTITY["email_verified"],
        "name": IDENTITY["name"],
        "preferred_username": IDENTITY["preferred_username"],
        "roles": IDENTITY["roles"],
    }
    return jwt.encode(claims, PRIVATE_KEY, algorithm="RS256", headers={"kid": "test-kid"})


def handler(request: httpx.Request) -> httpx.Response:
    if request.url == "http://oidc.test/oauth/token":
        REQUEST["calls"] += 1
        form = parse_qs(request.content.decode())
        expected_auth = "Basic " + base64.b64encode(b"quant-web-test:quant-secret-test").decode()
        if request.headers.get("authorization") != expected_auth:
            return httpx.Response(401, json={"error": "invalid_client"})
        if form.get("grant_type") != ["authorization_code"] or form.get("code") != ["test-code"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        verifier = (form.get("code_verifier") or [""])[0]
        challenge = b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        if challenge != REQUEST["challenge"]:
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE"})
        if form.get("redirect_uri") != ["http://testserver/api/auth/oidc/callback"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": "access-test", "id_token": make_id_token(), "token_type": "Bearer"})
    if request.url == "http://oidc.test/oauth/jwks":
        return httpx.Response(200, json={"keys": [JWK]})
    return httpx.Response(404, json={"error": "not_found"})


oidc._http_transport = httpx.MockTransport(handler)
oidc.clear_jwks_cache()

client = TestClient(appmod.app, follow_redirects=False)
S = dbmod.SessionLocal


def start_login():
    resp = client.get("/api/auth/oidc/login")
    check(resp.status_code == 302, "login 302 到授权端点")
    url = urlsplit(resp.headers["location"])
    q = parse_qs(url.query)
    check(url.scheme + "://" + url.netloc + url.path == "http://oidc.test/oauth/authorize", "授权端点正确")
    check(q["response_type"] == ["code"] and q["client_id"] == ["quant-web-test"], "response_type/client_id 正确")
    check(q["code_challenge_method"] == ["S256"] and len(q["code_challenge"][0]) == 43, "使用 PKCE S256")
    REQUEST["challenge"] = q["code_challenge"][0]
    REQUEST["nonce"] = q["nonce"][0]
    check(client.cookies.get("qw_oidc_state") == q["state"][0], "state Cookie 已下发且与授权请求一致")
    return q["state"][0]


def callback(state, code="test-code"):
    return client.get("/api/auth/oidc/callback", params={"code": code, "state": state})


def exchange(resp):
    loc = resp.headers.get("location", "")
    prefix = "/#sso_code="
    return loc[len(prefix):] if loc.startswith(prefix) else None


print("== 1. 新用户（管理员）完整登录 ==")
check(client.get("/api/auth/oidc/status").json().get("enabled") is True, "OIDC status=enabled")
state = start_login()
with S() as d:
    row = d.query(OidcAuthState).order_by(OidcAuthState.id.desc()).first()
    check(row is not None and row.state_hash == oidc.hash_state(state), "state 已落库")
    check(row is not None and b64url(hashlib.sha256(row.code_verifier.encode("ascii")).digest()) == REQUEST["challenge"],
          "code_verifier 与 challenge 匹配")
resp = callback(state)
code = exchange(resp)
check(resp.status_code == 302 and code, "callback 302 到带一次性码的前端")
check("qw_oidc_state" not in client.cookies, "state Cookie 用后清除")
with S() as d:
    u = d.query(User).filter(User.email == "sso-admin@example.com").first()
    check(u is not None and u.is_admin == 1 and not u.disabled, "SSO 新用户创建成功且按 roles 授管理员")
    check(u is not None and u.password_hash == "!oidc", "SSO 用户本地密码为不可登录占位值")
    ident = d.query(OidcIdentity).filter(OidcIdentity.subject == "usr_sso_admin").first()
    check(ident is not None and u is not None and ident.user_id == u.id, "oidc_identities 关联写入")
    lc = d.query(OidcLoginCode).first()
    check(lc is not None and lc.code_hash == oidc.hash_login_code(code), "一次性交接码仅存哈希")

resp = client.post("/api/auth/oidc/exchange", json={"code": code})
check(resp.status_code == 200, "exchange 返回 200")
data = resp.json()
check(data.get("token") and data.get("email") == "sso-admin@example.com" and data.get("is_admin") is True,
      "exchange 返回 quant 本地 token / email / is_admin")
me = client.get("/api/auth/me", headers={"Authorization": "Bearer " + data.get("token", "")})
check(me.status_code == 200 and me.json().get("is_admin") is True, "本地 Bearer token 可访问 /api/auth/me（管理员）")
replay = client.post("/api/auth/oidc/exchange", json={"code": code})
check(replay.status_code == 400, "一次性交接码重放被拒绝")
with S() as d:
    check(d.query(User).filter(User.email == "sso-admin@example.com").count() == 1, "重复交换未重复建号")

print("== 2. 已绑定用户再次登录复用同一账号 ==")
state = start_login()
resp = callback(state)
code2 = exchange(resp)
check(resp.status_code == 302 and code2, "第二次登录 callback 成功")
resp2 = client.post("/api/auth/oidc/exchange", json={"code": code2})
check(resp2.status_code == 200, "第二次 exchange 成功")
with S() as d:
    check(d.query(User).filter(User.email == "sso-admin@example.com").count() == 1, "未重复创建用户")
    check(d.query(OidcIdentity).filter(OidcIdentity.subject == "usr_sso_admin").count() == 1, "未重复创建身份关联")

print("== 3. state 不匹配 / 伪造回调拒绝 ==")
start_login()
bad = callback("not-the-state")
check(bad.status_code == 302 and bad.headers["location"] == "/#sso_error=oidc_state_invalid", "state 不匹配 → oidc_state_invalid")
# 清理未消费 state 后发起新流程
state = start_login()
IDENTITY["bad_nonce"] = True
resp = callback(state)
check(resp.headers.get("location") == "/#sso_error=oidc_id_token_invalid", "nonce 不匹配 → oidc_id_token_invalid")
IDENTITY["bad_nonce"] = False

print("== 4. 已有本地账号邮箱：默认拒绝自动认领 ==")
with S() as d:
    local = User(email="clash@example.com", password_hash=appmod.hash_password("localpass1"), is_admin=0, disabled=0)
    d.add(local)
    d.commit()
    local_id = local.id
IDENTITY.update({"sub": "usr_clash", "email": "clash@example.com", "roles": ["user"]})
state = start_login()
resp = callback(state)
check(resp.headers.get("location") == "/#sso_error=oidc_email_conflict", "默认按已验证邮箱登录已有账号 → oidc_email_conflict")
with S() as d:
    check(d.query(OidcIdentity).filter(OidcIdentity.subject == "usr_clash").first() is None, "未写入身份关联")
    check(d.query(User).filter(User.email == "clash@example.com").count() == 1, "未新建或合并本地账号")

print("== 5. 显式迁移开关 OIDC_AUTO_LINK_EMAIL=1：按已验证邮箱关联已有账号 ==")
os.environ["OIDC_AUTO_LINK_EMAIL"] = "1"
state = start_login()
resp = callback(state)
code3 = exchange(resp)
check(resp.status_code == 302 and code3 is not None, "开启迁移开关后 callback 成功")
resp = client.post("/api/auth/oidc/exchange", json={"code": code3})
check(resp.status_code == 200 and resp.json().get("is_admin") is False, "exchange 成功且保留原用户权限（非管理员）")
with S() as d:
    ident = d.query(OidcIdentity).filter(OidcIdentity.subject == "usr_clash").first()
    check(ident is not None and ident.user_id == local_id, "身份关联到既有本地用户")
os.environ["OIDC_AUTO_LINK_EMAIL"] = "0"

print("== 6. 禁用账号拒绝 ==")
with S() as d:
    u = d.get(User, local_id)
    u.disabled = 1
    d.commit()
state = start_login()
resp = callback(state)
check(resp.headers.get("location") == "/#sso_error=oidc_account_disabled", "已禁用账号 → oidc_account_disabled")
with S() as d:
    u = d.get(User, local_id)
    u.disabled = 0
    d.commit()

print("== 7. 未验证邮箱拒绝 ==")
IDENTITY.update({"sub": "usr_unverified", "email": "unverified@example.com", "email_verified": False})
state = start_login()
resp = callback(state)
check(resp.headers.get("location") == "/#sso_error=oidc_email_unverified", "email_verified=false → oidc_email_unverified")
IDENTITY["email_verified"] = True

print("")
print(f"通过 {ok}，失败 {fail}")
if fail:
    raise SystemExit(1)
raise SystemExit(0)

