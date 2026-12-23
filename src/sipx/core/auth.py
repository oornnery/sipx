"""SIP Digest authentication, client and server side (RFC 3261 §22, RFC 8760).

Client side
-----------

:class:`AuthDigest` answers ``401`` and ``407`` challenges. It follows the
httpx auth-flow pattern: :meth:`AuthDigest.auth_flow` is a generator that
yields requests and receives responses, so it works with any transport and is
easy to drive in tests::

    flow = auth.auth_flow(request)
    request = next(flow)               # the original request
    request = flow.send(response_401)  # the same request with Authorization
    flow.send(response_200)            # StopIteration: done

The retried request gets a new Via branch and CSeq + 1, as RFC 3261 §22.2
requires; the caller sends it as a new transaction.

When a response carries several challenges (RFC 8760 lets a server offer one
per algorithm), the strongest supported algorithm wins: SHA-512-256, then
SHA-256, then MD5. ``-sess`` variants, ``qop=auth`` and legacy challenges
without ``qop`` (RFC 2069, still sent by some PBXs) are supported;
``qop=auth-int`` is not. Non-ASCII text is hashed as UTF-8 (RFC 7616 §3.4).

Server side
-----------

:class:`DigestServer` issues challenges and verifies ``Authorization``
headers for a UAS or registrar. Nonces are stateless: a timestamp plus an
HMAC over it, so no per-client storage is needed and expired or forged nonces
are detected. Replay of a captured response inside the nonce lifetime is not
tracked; keep ``nonce_ttl`` short where that matters.

Passwords are never part of ``repr()`` and never written to a header.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§22)
 * RFC 2617: HTTP Authentication: Basic and Digest Access Authentication
 * RFC 7616: HTTP Digest Access Authentication
 * RFC 8760: Using SHA-256 and SHA-512/256 in SIP Digest Authentication
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from secrets import token_bytes, token_hex

from sipx.core.errors import AuthError, ParseError
from sipx.core.message import Request, Response, new_branch
from sipx.core.message.headers import CSeq, Headers, Via, canonical_name, is_token
from sipx.core.message.uri import URI

_HASHES = {
    "MD5": "md5",
    "SHA-256": "sha256",
    "SHA-512-256": "sha512_256",
}
# Strongest first. Used to pick among several challenges.
_PREFERENCE = ("SHA-512-256", "SHA-256", "MD5")
_MAX_PARAMETERS = 32
_MAX_HEADER_BYTES = 4096


def _hash(algorithm: str, data: str) -> str:
    base = algorithm.upper().removesuffix("-SESS")
    return hashlib.new(_HASHES[base], data.encode(), usedforsecurity=False).hexdigest()


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _equal(expected: str, received: str) -> bool:
    # compare_digest raises TypeError on non-ASCII str; bytes are always accepted.
    return hmac.compare_digest(expected.encode(), received.encode())


def parse_auth_parameters(value: str) -> tuple[str, dict[str, str]]:
    """Split ``Scheme k=v, k="quoted"`` into the scheme and a parameter dict.

    Parameter names are lower-cased. Quoted values are unescaped. Unknown
    parameters are kept.

    Raises:
        ParseError: the value is malformed (``category == "invalid-auth"``).
    """
    if len(value) > _MAX_HEADER_BYTES:
        raise ParseError("auth header is too long", category="invalid-auth")
    scheme, _, rest = value.strip(" \t").partition(" ")
    if not is_token(scheme):
        raise ParseError("auth scheme is not a token", category="invalid-auth")
    parameters: dict[str, str] = {}
    index, length = 0, len(rest)
    while True:
        while index < length and rest[index] in " \t,":
            index += 1
        if index == length:
            return scheme, parameters
        start = index
        while index < length and rest[index] not in "= \t,":
            index += 1
        name = rest[start:index].lower()
        while index < length and rest[index] in " \t":
            index += 1
        if not is_token(name) or index == length or rest[index] != "=":
            raise ParseError("auth parameter is malformed", category="invalid-auth")
        index += 1
        while index < length and rest[index] in " \t":
            index += 1
        if index < length and rest[index] == '"':
            index += 1
            characters: list[str] = []
            while True:
                if index == length:
                    raise ParseError(
                        "auth parameter has an unterminated quote",
                        category="invalid-auth",
                    )
                character = rest[index]
                index += 1
                if character == '"':
                    break
                if character == "\\" and index < length:
                    character = rest[index]
                    index += 1
                characters.append(character)
            item = "".join(characters)
        else:
            start = index
            while index < length and rest[index] not in " \t,":
                index += 1
            item = rest[start:index]
        if any((ord(c) < 32 and c != "\t") or ord(c) == 127 for c in item):
            raise ParseError(
                "auth parameter contains a control character", category="invalid-auth"
            )
        if name in parameters:
            raise ParseError("auth parameter is repeated", category="invalid-auth")
        parameters[name] = item
        if len(parameters) > _MAX_PARAMETERS:
            raise ParseError("too many auth parameters", category="invalid-auth")


@dataclass(frozen=True, slots=True)
class DigestChallenge:
    """A parsed ``WWW-Authenticate`` or ``Proxy-Authenticate`` Digest challenge.

    Attributes:
        algorithm: canonical upper-case name, e.g. ``"SHA-256"`` or ``"MD5-SESS"``.
        qop: offered quality-of-protection values; empty for RFC 2069 challenges.
    """

    realm: str
    nonce: str
    algorithm: str = "MD5"
    qop: tuple[str, ...] = ()
    opaque: str | None = None
    stale: bool = False

    @classmethod
    def parse(cls, value: str) -> DigestChallenge:
        """Parse a challenge header value.

        Raises:
            ParseError: not a Digest challenge, or malformed.
            AuthError: the algorithm is not supported.
        """
        scheme, parameters = parse_auth_parameters(value)
        if scheme.lower() != "digest":
            raise ParseError("challenge is not Digest", category="invalid-auth")
        if "realm" not in parameters or "nonce" not in parameters:
            raise ParseError("challenge needs realm and nonce", category="invalid-auth")
        algorithm = parameters.get("algorithm", "MD5").upper()
        if algorithm.removesuffix("-SESS") not in _HASHES:
            raise AuthError("unsupported Digest algorithm")
        qop = tuple(
            item.strip().lower()
            for item in parameters.get("qop", "").split(",")
            if item.strip()
        )
        return cls(
            realm=parameters["realm"],
            nonce=parameters["nonce"],
            algorithm=algorithm,
            qop=qop,
            opaque=parameters.get("opaque"),
            stale=parameters.get("stale", "").lower() == "true",
        )

    def __str__(self) -> str:
        parts = [
            f"realm={_quote(self.realm)}",
            f"nonce={_quote(self.nonce)}",
            f"algorithm={self.algorithm}",
        ]
        if self.qop:
            parts.append(f'qop="{",".join(self.qop)}"')
        if self.opaque is not None:
            parts.append(f"opaque={_quote(self.opaque)}")
        if self.stale:
            parts.append("stale=true")
        return "Digest " + ", ".join(parts)


def select_challenge(values: tuple[str, ...] | list[str]) -> DigestChallenge:
    """Pick the strongest supported challenge from several header values.

    Values that fail to parse or use an unsupported algorithm are skipped.

    Raises:
        AuthError: none of the values is a usable Digest challenge.
    """
    usable: list[DigestChallenge] = []
    for value in values:
        try:
            usable.append(DigestChallenge.parse(value))
        except ParseError, AuthError:
            continue
    if not usable:
        raise AuthError("no supported Digest challenge")
    return min(
        usable,
        key=lambda c: _PREFERENCE.index(c.algorithm.removesuffix("-SESS")),
    )


def compute_response(
    challenge: DigestChallenge,
    *,
    method: str,
    uri: str,
    username: str,
    password: str,
    cnonce: str = "",
    nc: int = 1,
    qop: str | None = None,
) -> str:
    """Compute the Digest ``response`` value (RFC 7616 §3.4.1).

    ``qop`` is ``"auth"`` or ``None`` for an RFC 2069
    challenge. ``cnonce`` is required with a qop or a ``-sess`` algorithm.
    """
    algorithm = challenge.algorithm
    ha1 = _hash(algorithm, f"{username}:{challenge.realm}:{password}")
    if algorithm.endswith("-SESS"):
        ha1 = _hash(algorithm, f"{ha1}:{challenge.nonce}:{cnonce}")
    ha2 = _hash(algorithm, f"{method}:{uri}")
    if qop is None:
        return _hash(algorithm, f"{ha1}:{challenge.nonce}:{ha2}")
    return _hash(algorithm, f"{ha1}:{challenge.nonce}:{nc:08x}:{cnonce}:{qop}:{ha2}")


def build_authorization(
    challenge: DigestChallenge,
    *,
    method: str,
    uri: str,
    username: str,
    password: str,
    nc: int = 1,
    cnonce: str | None = None,
) -> str:
    """Build an ``Authorization`` or ``Proxy-Authorization`` header value.

    Uses ``qop=auth`` when offered, or the RFC 2069 form when no qop is.

    Raises:
        AuthError: the challenge offers only other qop values.
    """
    if challenge.qop and "auth" not in challenge.qop:
        raise AuthError("no supported qop in challenge")
    qop = "auth" if challenge.qop else None
    if cnonce is None:
        cnonce = token_hex(8)
    needs_cnonce = qop is not None or challenge.algorithm.endswith("-SESS")
    response = compute_response(
        challenge,
        method=method,
        uri=uri,
        username=username,
        password=password,
        cnonce=cnonce,
        nc=nc,
        qop=qop,
    )
    parts = [
        f"username={_quote(username)}",
        f"realm={_quote(challenge.realm)}",
        f"nonce={_quote(challenge.nonce)}",
        f"uri={_quote(uri)}",
        f"response={_quote(response)}",
        f"algorithm={challenge.algorithm}",
    ]
    if needs_cnonce:
        parts.append(f"cnonce={_quote(cnonce)}")
    if challenge.opaque is not None:
        parts.append(f"opaque={_quote(challenge.opaque)}")
    if qop is not None:
        parts += [f"qop={qop}", f"nc={nc:08x}"]
    return "Digest " + ", ".join(parts)


@dataclass(slots=True)
class AuthDigest:
    """Credentials that answer Digest challenges.

    Args:
        username: the authentication user name (often the extension).
        password: the password. Hidden from ``repr()``.
        max_attempts: how many challenged retries one request may make
            before giving up. A ``stale=true`` challenge always gets one
            extra retry with the new nonce.
    """

    username: str
    password: str = field(repr=False)
    max_attempts: int = 2
    _nonce_counts: dict[str, int] = field(default_factory=dict, repr=False)

    def auth_flow(self, request: Request) -> Generator[Request, Response]:
        """Drive one request through any Digest challenges.

        Yields the request to send and receives its final response. Returns
        when the response is not a 401/407, or when retries are exhausted;
        the caller then hands the last response to the user, as httpx does.
        Raises :class:`AuthError` when no challenge can be answered.
        """
        response = yield request
        attempts = 0
        stale_retry_used = False
        answered: set[tuple[int, str]] = set()  # (status, realm)
        while response.status_code in (401, 407):
            header = (
                "WWW-Authenticate"
                if response.status_code == 401
                else ("Proxy-Authenticate")
            )
            challenge = select_challenge(response.headers.get_all(header))
            # Asked again with a good nonce: the password is wrong, and a
            # second try counts towards an account lockout (RFC 3261 §22.1).
            asked = (response.status_code, challenge.realm)
            if asked in answered and not challenge.stale:
                return
            answered.add(asked)
            stale = challenge.stale and not stale_retry_used
            if attempts >= self.max_attempts and not stale:
                return
            if stale:
                stale_retry_used = True
            else:
                attempts += 1
            request = self.authorize(
                request, challenge, proxy=response.status_code == 407
            )
            response = yield request

    def authorize(
        self,
        request: Request,
        challenge: DigestChallenge | Response,
        *,
        proxy: bool = False,
    ) -> Request:
        """Return a copy of ``request`` that answers ``challenge``.

        ``challenge`` is a parsed challenge or the 401/407 itself, whose
        strongest challenge is used (a 407 answers with
        Proxy-Authorization). The copy has the credentials header, a new top
        Via branch and the CSeq number incremented (RFC 3261 §22.2).

        Raises:
            AuthError: the response has no usable Digest challenge.
        """
        if isinstance(challenge, Response):
            proxy = challenge.status_code == 407
            header = "Proxy-Authenticate" if proxy else "WWW-Authenticate"
            challenge = select_challenge(challenge.headers.get_all(header))
        nc = self._nonce_counts.get(challenge.nonce, 0) + 1
        self._nonce_counts = {challenge.nonce: nc}  # only the latest nonce matters
        value = build_authorization(
            challenge,
            method=request.method,
            uri=request.uri.to_wire(),
            username=self.username,
            password=self.password,
            nc=nc,
        )
        name = "Proxy-Authorization" if proxy else "Authorization"
        rebuilt: list[tuple[str, str]] = []
        top_done = False
        for field_name, field_value in request.headers:
            key = canonical_name(field_name)
            if key == name.lower() and _realm_of(field_value) == challenge.realm:
                continue  # replaced below; credentials for other realms stay
            if key == "cseq":
                cseq = CSeq.parse(field_value)
                field_value = str(CSeq(cseq.number + 1, cseq.method))
            elif key == "via" and not top_done:
                vias = list(Via.parse_all(field_value))
                vias[0] = vias[0].with_parameter("branch", new_branch())
                field_value = ", ".join(str(via) for via in vias)
                top_done = True
            rebuilt.append((field_name, field_value))
        rebuilt.append((name, value))
        headers = Headers(rebuilt)
        return Request(request.method, request.uri, headers, request.body)


def _realm_of(value: str) -> str | None:
    try:
        return parse_auth_parameters(value)[1].get("realm")
    except ParseError:
        return None


@dataclass(frozen=True, slots=True)
class DigestCredentials:
    """A parsed ``Authorization`` header (what a client sent)."""

    username: str
    realm: str
    nonce: str
    uri: str
    response: str
    algorithm: str = "MD5"
    qop: str | None = None
    nc: int = 0
    cnonce: str = ""
    opaque: str | None = None

    @classmethod
    def parse(cls, value: str) -> DigestCredentials:
        """Parse an ``Authorization``/``Proxy-Authorization`` value.

        Raises:
            ParseError: not Digest, malformed, or missing required fields.
        """
        scheme, parameters = parse_auth_parameters(value)
        required = ("username", "realm", "nonce", "uri", "response")
        if scheme.lower() != "digest" or any(n not in parameters for n in required):
            raise ParseError("credentials are incomplete", category="invalid-auth")
        nc_text = parameters.get("nc", "0")
        try:
            nc = int(nc_text, 16)
        except ValueError as exc:
            raise ParseError("nc is not hex", category="invalid-auth") from exc
        return cls(
            username=parameters["username"],
            realm=parameters["realm"],
            nonce=parameters["nonce"],
            uri=parameters["uri"],
            response=parameters["response"],
            algorithm=parameters.get("algorithm", "MD5").upper(),
            qop=parameters.get("qop"),
            nc=nc,
            cnonce=parameters.get("cnonce", ""),
            opaque=parameters.get("opaque"),
        )


def _names(text: str, uri: URI) -> bool:
    """Whether a ``uri`` parameter names the Request-URI (RFC 7616 §3.4.6)."""
    try:
        return URI.parse(text) == uri
    except ParseError:
        return text == uri.to_wire()


type PasswordLookup = Callable[[str, str], str | None]
"""``lookup(username, realm)`` returns the password, or ``None`` if unknown."""


@dataclass(slots=True)
class DigestServer:
    """Issue and verify Digest challenges for one realm.

    Args:
        realm: the protection realm, usually the SIP domain.
        passwords: ``lookup(username, realm) -> password | None``.
        algorithm: algorithm to challenge with.
        nonce_ttl: seconds a nonce stays valid. An expired nonce yields a
            new challenge with ``stale=true``.
        secret: HMAC key for nonces. Random per instance by default; share
            it between processes that must accept each other's nonces.
    """

    realm: str
    passwords: PasswordLookup = field(repr=False)
    algorithm: str = "SHA-256"
    nonce_ttl: float = 300.0
    secret: bytes = field(default_factory=lambda: token_bytes(32), repr=False)

    def __post_init__(self) -> None:
        self.algorithm = self.algorithm.upper()
        if self.algorithm.removesuffix("-SESS") not in _HASHES:
            raise ValueError("unsupported Digest algorithm")

    def challenge(self, now: float, *, stale: bool = False) -> DigestChallenge:
        """Create a challenge with a fresh nonce. ``now`` is a Unix timestamp."""
        timestamp = f"{int(now):x}"
        salt = token_hex(4)
        nonce = f"{timestamp}.{salt}.{self._sign(timestamp, salt)}"
        return DigestChallenge(
            realm=self.realm,
            nonce=nonce,
            algorithm=self.algorithm,
            qop=("auth",),
            stale=stale,
        )

    def verify(
        self, request: Request, now: float, *, proxy: bool = False
    ) -> str | None:
        """Check the request's credentials for this realm.

        Returns the authenticated username, or ``None`` when the request has
        no valid credentials for this realm. Use :meth:`challenge_response`
        to build the 401/407 to send back in that case. The credentials must
        be for this Request-URI, so a proxy that rewrites it on the way
        makes them invalid.
        """
        name = "Proxy-Authorization" if proxy else "Authorization"
        for value in request.headers.get_all(name):
            try:
                credentials = DigestCredentials.parse(value)
            except ParseError:
                continue
            if credentials.realm != self.realm:
                continue
            if self._nonce_age(credentials.nonce, now) is None:
                continue
            # Our challenges always offer qop=auth; refuse the RFC 2069 downgrade.
            if credentials.algorithm != self.algorithm or credentials.qop != "auth":
                continue
            password = self.passwords(credentials.username, self.realm)
            if password is None:
                continue
            challenge = DigestChallenge(
                self.realm, credentials.nonce, self.algorithm, ("auth",)
            )
            expected = compute_response(
                challenge,
                method=request.method,
                uri=credentials.uri,
                username=credentials.username,
                password=password,
                cnonce=credentials.cnonce,
                nc=credentials.nc,
                qop=credentials.qop,
            )
            if _equal(expected, credentials.response) and _names(
                credentials.uri, request.uri
            ):
                return credentials.username
        return None

    def challenge_response(
        self, request: Request, now: float, *, proxy: bool = False
    ) -> Response:
        """Build the 401 (or 407) for a request that :meth:`verify` rejected.

        Marks the challenge ``stale=true`` when the request carried a
        correctly signed but expired nonce, so the client retries without
        asking the user again.
        """
        stale = any(
            self._nonce_age(credentials.nonce, now) is None
            and self._nonce_signed(credentials.nonce)
            for credentials in _parse_all(
                request.headers.get_all(
                    "Proxy-Authorization" if proxy else "Authorization"
                )
            )
        )
        challenge = self.challenge(now, stale=stale)
        header = "Proxy-Authenticate" if proxy else "WWW-Authenticate"
        return Response.for_request(
            request, 407 if proxy else 401, headers=[(header, str(challenge))]
        )

    def _sign(self, timestamp: str, salt: str) -> str:
        message = f"{timestamp}.{salt}.{self.realm}".encode()
        return hmac.new(self.secret, message, hashlib.sha256).hexdigest()[:32]

    def _nonce_signed(self, nonce: str) -> bool:
        parts = nonce.split(".")
        return len(parts) == 3 and _equal(self._sign(parts[0], parts[1]), parts[2])

    def _nonce_age(self, nonce: str, now: float) -> float | None:
        """Age of a valid, unexpired nonce in seconds; ``None`` otherwise."""
        if not self._nonce_signed(nonce):
            return None
        try:
            issued = int(nonce.split(".")[0], 16)
        except ValueError:
            return None
        age = now - issued
        return age if 0 <= age <= self.nonce_ttl else None


def _parse_all(values: tuple[str, ...]) -> list[DigestCredentials]:
    parsed = []
    for value in values:
        try:
            parsed.append(DigestCredentials.parse(value))
        except ParseError:
            continue
    return parsed
