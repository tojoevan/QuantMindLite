# -*- coding: utf-8 -*-
"""Study3D ID（OpenID Connect）登录助手。

quant-web 作为 RP：授权码 + PKCE S256，服务端换码，RS256 ID Token 验签。
只依赖标准库 + httpx + PyJWT；state / 一次性交接码持久化由 app.py 负责。

配置（环境变量，未配置 CLIENT_ID/CLIENT_SECRET 时自动禁用）：
  OIDC_ISSUER          默认 https://auth.study3d.com
  OIDC_CLIENT_ID       Study3D ID 应用 client_id
  OIDC_CLIENT_SECRET   Study3D ID 应用 client_secret
  OIDC_REDIRECT_URI    默认 https://quant.study3d.com/api/auth/oidc/callback
  OIDC_SCOPE           默认 "openid profile email roles"
  OIDC_AUTO_LINK_EMAIL 默认 0；1 时允许按已验证邮箱关联已有 quant 本地账号
  OIDC_COOKIE_SECURE   默认 1；本地 http 调试可设 0
"""
import base64
import hashlib
import logging
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
import jwt

logger = logging.getLogger("quant-web.oidc")

_HTTP_TIMEOUT = 10.0
_JWKS_TTL_SECONDS = 300
_http_transport: Optional[httpx.BaseTransport] = None  # 测试可注入 MockTransport
_jwks_cache: dict[str, Any] = {"url": "", "expires": 0.0, "data": None}


class OidcError(Exception):
    """可预期的 OIDC 失败；``code`` 用于跳回前端时给出可读提示。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    client_id: str
    client_secret: str
    redirect_uri: str
    scope: str
    auto_link_email: bool
    cookie_secure: bool

    @property
    def enabled(self) -> bool:
        return bool(self.issuer and self.client_id and self.client_secret and self.redirect_uri)

    @property
    def authorize_endpoint(self) -> str:
        return f"{self.issuer}/oauth/authorize"

    @property
    def token_endpoint(self) -> str:
        return f"{self.issuer}/oauth/token"

    @property
    def jwks_uri(self) -> str:
        return f"{self.issuer}/oauth/jwks"


def _truthy(value: Optional[str], default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def get_config() -> OidcConfig:
    issuer = (os.environ.get("OIDC_ISSUER") or "https://auth.study3d.com").strip().rstrip("/")
    return OidcConfig(
        issuer=issuer,
        client_id=(os.environ.get("OIDC_CLIENT_ID") or "").strip(),
        client_secret=(os.environ.get("OIDC_CLIENT_SECRET") or "").strip(),
        redirect_uri=(os.environ.get("OIDC_REDIRECT_URI") or "https://quant.study3d.com/api/auth/oidc/callback").strip(),
        scope=(os.environ.get("OIDC_SCOPE") or "openid profile email roles").strip(),
        auto_link_email=_truthy(os.environ.get("OIDC_AUTO_LINK_EMAIL"), False),
        cookie_secure=_truthy(os.environ.get("OIDC_COOKIE_SECURE"), True),
    )


def _client() -> httpx.Client:
    return httpx.Client(timeout=_HTTP_TIMEOUT, transport=_http_transport)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_state(state: str) -> str:
    return _sha256_hex(state)


def hash_login_code(code: str) -> str:
    return _sha256_hex(code)


def new_login_material() -> tuple[str, str, str, str]:
    """返回 (state, nonce, code_verifier, code_challenge)。"""
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return state, nonce, verifier, challenge


def new_login_code() -> str:
    return secrets.token_urlsafe(32)


def build_authorize_url(state: str, nonce: str, code_challenge: str, cfg: Optional[OidcConfig] = None) -> str:
    cfg = cfg or get_config()
    params = {
        "response_type": "code",
        "client_id": cfg.client_id,
        "redirect_uri": cfg.redirect_uri,
        "scope": cfg.scope,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{cfg.authorize_endpoint}?{urlencode(params)}"


def exchange_code(code: str, code_verifier: str, cfg: Optional[OidcConfig] = None) -> dict:
    """服务端用授权码 + PKCE verifier 换取令牌；返回 token endpoint JSON。"""
    cfg = cfg or get_config()
    try:
        with _client() as client:
            resp = client.post(
                cfg.token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": cfg.redirect_uri,
                    "code_verifier": code_verifier,
                },
                auth=(cfg.client_id, cfg.client_secret),
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as exc:
        logger.warning("OIDC token exchange network error: %s", exc.__class__.__name__)
        raise OidcError("oidc_unavailable", "无法连接统一认证平台") from exc
    try:
        payload = resp.json()
    except ValueError as exc:
        raise OidcError("oidc_token_failed", "统一认证平台返回异常响应") from exc
    if resp.status_code != 200 or not isinstance(payload, dict) or not payload.get("id_token"):
        desc = ""
        if isinstance(payload, dict):
            desc = str(payload.get("error_description") or payload.get("error") or "")
        logger.warning("OIDC token exchange failed: http=%s detail=%s", resp.status_code, desc[:200])
        raise OidcError("oidc_token_failed", "统一认证换取令牌失败，请重试")
    return payload


def clear_jwks_cache() -> None:
    _jwks_cache.update({"url": "", "expires": 0.0, "data": None})


def _get_jwks(cfg: OidcConfig, *, force: bool = False) -> dict:
    now = time.time()
    if (
        not force
        and _jwks_cache.get("data")
        and _jwks_cache.get("url") == cfg.jwks_uri
        and _jwks_cache.get("expires", 0) > now
    ):
        return _jwks_cache["data"]
    try:
        with _client() as client:
            resp = client.get(cfg.jwks_uri, headers={"Accept": "application/json"})
        if resp.status_code != 200:
            raise ValueError(f"http {resp.status_code}")
        data = resp.json()
        if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
            raise ValueError("bad jwks")
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("OIDC JWKS fetch failed: %s", exc.__class__.__name__)
        raise OidcError("oidc_unavailable", "无法读取统一认证公钥") from exc
    _jwks_cache.update({"url": cfg.jwks_uri, "expires": now + _JWKS_TTL_SECONDS, "data": data})
    return data


def _find_jwk(kid: Optional[str], jwks: dict) -> Optional[dict]:
    keys = [k for k in (jwks.get("keys") or []) if isinstance(k, dict)]
    if kid:
        for key in keys:
            if key.get("kid") == kid:
                return key
        return None
    return keys[0] if len(keys) == 1 else None


def verify_id_token(id_token: str, expected_nonce: str, cfg: Optional[OidcConfig] = None) -> dict:
    """校验 RS256 签名、iss、aud、exp 与 nonce，返回 claims。"""
    cfg = cfg or get_config()
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise OidcError("oidc_id_token_invalid", "ID Token 格式无效") from exc
    if header.get("alg") != "RS256":
        raise OidcError("oidc_id_token_invalid", "ID Token 签名算法不受支持")
    kid = header.get("kid")
    jwk = _find_jwk(kid, _get_jwks(cfg))
    if jwk is None and kid:
        jwk = _find_jwk(kid, _get_jwks(cfg, force=True))
    if jwk is None:
        raise OidcError("oidc_id_token_invalid", "ID Token 签名密钥不存在")
    try:
        key = jwt.PyJWK.from_dict(jwk).key
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=cfg.client_id,
            issuer=cfg.issuer,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        logger.warning("OIDC ID token verification failed: %s", exc.__class__.__name__)
        raise OidcError("oidc_id_token_invalid", "ID Token 验证失败") from exc
    if claims.get("token_use") not in (None, "id"):
        raise OidcError("oidc_id_token_invalid", "令牌类型错误")
    if not expected_nonce or claims.get("nonce") != expected_nonce:
        raise OidcError("oidc_id_token_invalid", "登录请求校验失败（nonce 不匹配）")
    return claims

