"""Checking call tokens: proof from Key that it allowed one agent to call one tool.

Key signs these with a private key only it holds; products check them with the public half. This is
separate from ``warden.tokens``, whose shared secret lets anyone who can check a token make one.

Needs the ``calls`` extra (``warden[calls]``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import jwt

from .exceptions import TokenExpired, TokenInvalid, UnknownSigningKey

ISSUER = "key"
# Names what the token is for, so another token Key signs can never pass as one of these.
TOKEN_TYPE = "diwata-call+jwt"
MAX_LIFETIME_SECONDS = 60
# How far apart Key's clock and a product's may be.
CLOCK_LEEWAY_SECONDS = 5


@dataclass(frozen=True)
class CallToken:
    """Who is calling, for whom, and which tool. Trust these over anything in the arguments."""

    person_id: str
    agent: str
    context: str
    role: str
    tool: str
    decision_id: str


def verify_call_token(token: str, audience: str, tool: str, keys: dict[str, Any]) -> CallToken:
    """Check a call token and return what it says.

    Args:
        token: The token from the ``Authorization`` header.
        audience: This product's catalog name, e.g. ``assay``.
        tool: The catalog name of the tool being called, e.g. ``assay.file_ticket``.
        keys: Key's published keys (the JSON from ``/.well-known/jwks.json``).

    Raises:
        UnknownSigningKey: Signed by a key not in ``keys``. Fetch them again, once, and retry.
        TokenExpired: Past its 60 seconds and the 5 allowed for clocks.
        TokenInvalid: Anything else.
    """
    try:
        call = _verify(token, audience, keys)
    except TokenInvalid:
        raise
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpired("token has expired") from exc
    except Exception as exc:
        # Broad on purpose: whatever a malformed token or key set trips over, the answer is no.
        raise TokenInvalid(f"invalid token: {type(exc).__name__}") from exc
    if call.tool != tool:
        raise TokenInvalid("token is for another tool")
    return call


def _verify(token: str, audience: str, keys: dict[str, Any]) -> CallToken:
    header = jwt.get_unverified_header(token)
    if header.get("typ") != TOKEN_TYPE:
        raise TokenInvalid("not a call token")
    kid = header.get("kid")
    match = [k for k in keys["keys"] if kid and k.get("kid") == kid]
    if not match:
        raise UnknownSigningKey("signed by an unknown key")
    claims = jwt.decode(
        token,
        jwt.PyJWK.from_dict(match[0], algorithm="EdDSA"),
        algorithms=["EdDSA"],
        audience=audience,
        issuer=ISSUER,
        leeway=CLOCK_LEEWAY_SECONDS,
        options={
            "require": ["iss", "aud", "sub", "jti", "iat", "exp"],
            "strict_aud": True,
        },
    )
    if claims["exp"] - claims["iat"] > MAX_LIFETIME_SECONDS:
        raise TokenInvalid("token lasts too long")
    words = {
        "person_id": claims["sub"],
        "agent": claims.get("agent"),
        "context": claims.get("context"),
        "role": claims.get("role"),
        "tool": claims.get("tool"),
        "decision_id": claims["jti"],
    }
    for name, value in words.items():
        if not isinstance(value, str) or not value:
            raise TokenInvalid(f"{name} is missing or malformed")
    return CallToken(**words)
