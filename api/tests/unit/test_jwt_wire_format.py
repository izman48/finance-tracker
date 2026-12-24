"""Our tokens are plain HS256 JWTs, whichever library signs them.

The tokens here are built with the standard library, so the tests hold across
a change of JWT library: sessions and links issued before a deploy keep
working after it, and forged or mistyped tokens are still refused.
"""
import base64
import hashlib
import hmac
import json
import time
import uuid

import pytest
from fastapi import HTTPException

from app.core import oauth_tokens
from app.core.config import get_settings
from app.core.security import create_access_token, decode_access_token, verify_oauth_state

settings = get_settings()
USER = str(uuid.uuid4())
HASHES = {"HS256": hashlib.sha256, "HS384": hashlib.sha384}


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _token(claims: dict, *, alg: str = "HS256", key: str = settings.secret_key) -> str:
    signed = ".".join(_b64(json.dumps(part).encode()) for part in ({"alg": alg, "typ": "JWT"}, claims))
    signature = hmac.new(key.encode(), signed.encode(), HASHES[alg]).digest() if alg in HASHES else b""
    return f"{signed}.{_b64(signature)}"


def _access(**over) -> dict:
    return {"sub": USER, "typ": "access", "sv": 3, "exp": int(time.time()) + 600, **over}


def _mcp(**over) -> dict:
    return {
        "sub": USER, "typ": "mcp_access", "aud": settings.mcp_resource_url, "cid": "client", "gid": str(uuid.uuid4()),
        "scope": "finance:read", "sv": 0, "iat": int(time.time()), "exp": int(time.time()) + 600, **over,
    }


def test_a_session_issued_by_any_library_is_accepted():
    data = decode_access_token(_token(_access()))
    assert (str(data.user_id), data.session_version) == (USER, 3)


def test_the_tokens_we_issue_are_standard_hs256():
    token = create_access_token({"sub": USER}, session_version=1)
    head, body, signature = token.split(".")
    assert json.loads(base64.urlsafe_b64decode(head + "==")) == {"alg": "HS256", "typ": "JWT"}
    expected = hmac.new(settings.secret_key.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    assert signature == _b64(expected)


@pytest.mark.parametrize("token", [
    _token(_access(), alg="none"),
    _token(_access(), alg="HS384"),
    _token(_access(), key="another-key-that-is-long-enough-for-hs256"),
    _token(_access(exp=int(time.time()) - 60)),
    _token(_access(aud="https://elsewhere.example")),
    "", "a.b.c", "not-a-token",
], ids=["alg none", "other algorithm", "wrong key", "expired", "for another audience", "empty", "junk parts", "junk"])
def test_forged_expired_or_broken_sessions_are_401(token):
    with pytest.raises(HTTPException) as refused:
        decode_access_token(token)
    assert refused.value.status_code == 401


def test_an_unsigned_oauth_state_is_refused():
    claims = {"sub": USER, "typ": "oauth_state", "exp": int(time.time()) + 600}
    assert verify_oauth_state(_token(claims)) == (USER, None)
    with pytest.raises(ValueError):
        verify_oauth_state(_token(claims, alg="none"))


def test_an_mcp_token_needs_our_audience_and_signature():
    assert str(oauth_tokens.decode_mcp_access_token(_token(_mcp())).user_id) == USER
    no_audience = _mcp()
    del no_audience["aud"]
    for bad in (_token(_mcp(aud="https://elsewhere.example")), _token(no_audience), _token(_mcp(), alg="none")):
        with pytest.raises(oauth_tokens.InvalidMcpToken):
            oauth_tokens.decode_mcp_access_token(bad)


def test_the_unverified_peek_only_reads_the_type():
    assert oauth_tokens._is_mcp_token(_token(_mcp(exp=1, aud="https://elsewhere.example"), key="wrong"))
    assert not oauth_tokens._is_mcp_token(_token(_access()))
    assert not oauth_tokens._is_mcp_token("not-a-token")
