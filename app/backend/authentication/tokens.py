"""A single issuer, local RS256 key ring and closed JWT access-token profile."""

import base64
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

MAX_TOKEN = 8192
MAX_LIFETIME = 900
_REQUIRED = frozenset({"iss", "sub", "aud", "client_id", "iat", "exp", "jti"})
_KID = re.compile(r"[A-Za-z0-9._-]{1,128}")
_IDENTIFIER = re.compile(r"[!-~]{1,256}")


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedSubject:
    issuer: str
    subject: str
    expires_at: int


def _identifier(value: object) -> bool:
    return type(value) is str and _IDENTIFIER.fullmatch(value) is not None


def _segment(value: str) -> bytes:
    if not value:
        raise ValueError
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if base64.urlsafe_b64encode(raw).rstrip(b"=") != value.encode("ascii"):
        raise ValueError
    return raw


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _object(segment: str) -> dict:
    data = json.loads(_segment(segment).decode("utf-8"), object_pairs_hook=_unique)
    if type(data) is not dict:
        raise ValueError
    return data


class AccessTokenVerifier:
    """Construct once per trusted issuer. Never select a verifier from token URLs."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        clients: frozenset[str],
        keys: Mapping[str, RSAPublicKey],
    ):
        if not _identifier(issuer) or not _identifier(audience):
            raise ValueError("Invalid issuer or audience")
        url = urlsplit(issuer)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or "?" in issuer
            or "#" in issuer
            or "\\" in issuer
        ):
            raise ValueError("Invalid issuer")
        if (
            type(clients) is not frozenset
            or not clients
            or not all(map(_identifier, clients))
            or audience in clients
        ):
            raise ValueError("Invalid client policy")
        ring = dict(keys)
        if not ring or any(
            type(kid) is not str
            or not _KID.fullmatch(kid)
            or not isinstance(key, RSAPublicKey)
            or key.key_size < 2048
            for kid, key in ring.items()
        ):
            raise ValueError("Invalid verification key configuration")
        self._issuer = issuer
        self._audience = audience
        self._clients = clients
        self._keys = MappingProxyType(ring)

    def verify(self, token: str) -> VerifiedSubject | None:
        """Accept only the compact credential. Never return arbitrary token claims."""
        if (
            type(token) is not str
            or not 0 < len(token) <= MAX_TOKEN
            or not token.isascii()
        ):
            return None
        try:
            header_part, payload_part, signature = token.split(".")
            header = _object(header_part)
            if (
                header.keys() != {"alg", "typ", "kid"}
                or header["alg"] != "RS256"
                or type(header["typ"]) is not str
                or not header["typ"].isascii()
                or header["typ"].lower() not in ("at+jwt", "application/at+jwt")
                or type(header["kid"]) is not str
            ):
                return None
            key = self._keys.get(header["kid"])
            if key is None:
                return None
            _segment(signature)
            # Reject duplicate names, coercions and unsupported extensions before
            # library decoding. No value is trusted until signature verification.
            data = _object(payload_part)
            if not _REQUIRED <= data.keys() <= _REQUIRED | {"nbf"}:
                return None
            if not all(
                _identifier(data[k]) for k in ("iss", "aud", "sub", "client_id", "jti")
            ):
                return None
            if not all(
                type(data[k]) is int and data[k] > 0
                for k in ("iat", "exp", "nbf")
                if k in data
            ):
                return None
            issued, expires = data["iat"], data["exp"]
            if not issued <= data.get("nbf", issued) < expires <= issued + MAX_LIFETIME:
                return None
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self._issuer,
                audience=self._audience,
                leeway=0,
                options={
                    "require": sorted(_REQUIRED),
                    "strict_aud": True,
                    "enforce_minimum_key_length": True,
                },
            )
            if claims != data or claims["client_id"] not in self._clients:
                return None
            return VerifiedSubject(self._issuer, claims["sub"], claims["exp"])
        except (ValueError, RecursionError, jwt.InvalidTokenError):
            return None
