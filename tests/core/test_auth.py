import pytest

from sipx.core.auth import (
    AuthDigest,
    DigestChallenge,
    DigestCredentials,
    DigestServer,
    build_authorization,
    compute_response,
    parse_auth_parameters,
    select_challenge,
)
from sipx.core.errors import AuthError, ParseError
from sipx.core.message import Request, Response
from sipx.core.message.uri import URI

RFC2617 = DigestChallenge(
    realm="testrealm@host.com",
    nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093",
    qop=("auth",),
    opaque="5ccc069c403ebaf9f0171e9517f40e41",
)
RFC7616_NONCE = "7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v"
RFC7616_CNONCE = "f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ"


def make_request(**extra: str) -> Request:
    headers = [
        ("Via", "SIP/2.0/UDP 192.0.2.1:5060;branch=z9hG4bK-one;rport"),
        ("Via", "SIP/2.0/UDP 192.0.2.9;branch=z9hG4bK-two"),
        ("From", "<sip:alice@example.com>;tag=1"),
        ("To", "<sip:alice@example.com>"),
        ("Call-ID", "call-1"),
        ("CSeq", "1 REGISTER"),
        *extra.items(),
    ]
    return Request("REGISTER", URI.parse("sip:example.com"), headers)


def challenge_response(request: Request, status: int, *values: str) -> Response:
    name = "WWW-Authenticate" if status == 401 else "Proxy-Authenticate"
    return Response.for_request(
        request, status, to_tag="srv", headers=[(name, v) for v in values]
    )


def test_rfc2617_md5_vector() -> None:
    response = compute_response(
        RFC2617,
        method="GET",
        uri="/dir/index.html",
        username="Mufasa",
        password="Circle Of Life",
        cnonce="0a4f113b",
        nc=1,
        qop="auth",
    )
    assert response == "6629fae49393a05397450978507c4ef1"


@pytest.mark.parametrize(
    ("algorithm", "expected"),
    [
        ("MD5", "8ca523f5e9506fed4657c9700eebdbec"),
        ("SHA-256", "753927fa0e85d155564e2e272a28d1802ca10daf4496794697cf8db5856cb6c1"),
    ],
)
def test_rfc7616_vectors(algorithm: str, expected: str) -> None:
    challenge = DigestChallenge(
        "http-auth@example.org", RFC7616_NONCE, algorithm, ("auth",)
    )
    response = compute_response(
        challenge,
        method="GET",
        uri="/dir/index.html",
        username="Mufasa",
        password="Circle of Life",
        cnonce=RFC7616_CNONCE,
        nc=1,
        qop="auth",
    )
    assert response == expected


def test_parse_challenge() -> None:
    challenge = DigestChallenge.parse(
        'Digest realm="asterisk", nonce="a\\"b", algorithm=sha-256, '
        'qop="auth,auth-int", opaque="", stale=TRUE'
    )
    assert challenge == DigestChallenge(
        "asterisk", 'a"b', "SHA-256", ("auth", "auth-int"), "", True
    )
    assert DigestChallenge.parse(str(challenge)) == challenge


@pytest.mark.parametrize(
    "value",
    [
        'Basic realm="x"',
        'Digest realm="x"',
        'Digest realm="x", nonce="unterminated',
        'Digest realm="x", realm="y", nonce="n"',
        'Digest realm="x\x01", nonce="n"',
        "Digest realm",
        "Digest =x",
    ],
)
def test_parse_challenge_rejects_malformed(value: str) -> None:
    with pytest.raises(ParseError):
        DigestChallenge.parse(value)


def test_parse_challenge_rejects_unknown_algorithm() -> None:
    with pytest.raises(AuthError):
        DigestChallenge.parse('Digest realm="x", nonce="n", algorithm=SHA-1')


def test_parse_auth_parameters_bounded() -> None:
    many = ", ".join(f"p{i}=v" for i in range(40))
    with pytest.raises(ParseError):
        parse_auth_parameters(f"Digest {many}")
    with pytest.raises(ParseError):
        parse_auth_parameters("Digest realm=" + "x" * 5000)


def test_select_strongest_challenge() -> None:
    chosen = select_challenge(
        [
            'Digest realm="r", nonce="1", algorithm=MD5',
            'Digest realm="r", nonce="2", algorithm=SHA-1',
            'Digest realm="r", nonce="3", algorithm=SHA-512-256',
            'Digest realm="r", nonce="4", algorithm=SHA-256',
        ]
    )
    assert chosen.nonce == "3"
    with pytest.raises(AuthError):
        select_challenge(['Digest realm="r", nonce="2", algorithm=SHA-1'])


def test_build_authorization_rfc2069_has_no_qop_or_cnonce() -> None:
    challenge = DigestChallenge("r", "n")
    value = build_authorization(
        challenge, method="REGISTER", uri="sip:x", username="u", password="p"
    )
    assert "qop" not in value
    assert "cnonce" not in value
    credentials = DigestCredentials.parse(value)
    assert credentials.response == compute_response(
        challenge, method="REGISTER", uri="sip:x", username="u", password="p"
    )


def test_build_authorization_quotes_and_round_trips() -> None:
    value = build_authorization(
        RFC2617,
        method="GET",
        uri="/dir/index.html",
        username='Mu"fa\\sa',
        password="Circle Of Life",
        cnonce="0a4f113b",
        nc=2,
    )
    credentials = DigestCredentials.parse(value)
    assert credentials.username == 'Mu"fa\\sa'
    assert credentials.nc == 2
    assert credentials.qop == "auth"
    assert credentials.opaque == RFC2617.opaque


def test_auth_int_only_challenge_is_refused() -> None:
    with pytest.raises(AuthError):
        AuthDigest("alice", "pw").authorize(
            make_request(), DigestChallenge("r", "n", qop=("auth-int",))
        )


def test_unsupported_qop() -> None:
    with pytest.raises(AuthError):
        build_authorization(
            DigestChallenge("r", "n", qop=("token",)),
            method="GET",
            uri="x",
            username="u",
            password="p",
        )


def test_password_not_in_repr() -> None:
    auth = AuthDigest("alice", "s3cret")
    assert "s3cret" not in repr(auth)
    server = DigestServer("r", lambda user, realm: "s3cret", secret=b"k")
    assert "s3cret" not in repr(server)


def test_auth_flow_retries_with_new_branch_and_cseq() -> None:
    auth = AuthDigest("alice", "pw")
    request = make_request(Authorization='Digest username="a", realm="other"')
    flow = auth.auth_flow(request)
    assert next(flow) is request

    retry = flow.send(
        challenge_response(request, 401, 'Digest realm="r", nonce="n", qop="auth"')
    )
    assert retry.cseq.number == 2
    assert retry.vias[0].branch != "z9hG4bK-one"
    assert retry.vias[0].has_parameter("rport")
    assert retry.vias[1].branch == "z9hG4bK-two"
    authorizations = retry.headers.get_all("Authorization")
    assert len(authorizations) == 2  # the other realm is kept
    credentials = DigestCredentials.parse(authorizations[-1])
    assert credentials.nc == 1

    with pytest.raises(StopIteration):
        flow.send(Response.for_request(retry, 200, to_tag="srv"))


def test_auth_flow_proxy_challenge() -> None:
    auth = AuthDigest("alice", "pw")
    request = make_request()
    flow = auth.auth_flow(request)
    next(flow)
    retry = flow.send(challenge_response(request, 407, 'Digest realm="p", nonce="n"'))
    assert "Proxy-Authorization" in retry.headers
    assert "Authorization" not in retry.headers


@pytest.mark.parametrize(
    ("status", "header"), [(401, "Authorization"), (407, "Proxy-Authorization")]
)
def test_authorize_takes_the_challenge_response(status: int, header: str) -> None:
    request = make_request()
    response = challenge_response(
        request,
        status,
        'Digest realm="r", nonce="n", algorithm=MD5',
        'Digest realm="r", nonce="n", algorithm=SHA-256',
    )
    retry = AuthDigest("alice", "pw").authorize(request, response)
    assert DigestCredentials.parse(retry.headers[header]).algorithm == "SHA-256"
    with pytest.raises(AuthError):
        AuthDigest("alice", "pw").authorize(request, Response.for_request(request, 401))


def test_auth_flow_gives_up_after_max_attempts() -> None:
    auth = AuthDigest("alice", "wrong", max_attempts=1)
    request = make_request()
    flow = auth.auth_flow(request)
    next(flow)
    retry = flow.send(challenge_response(request, 401, 'Digest realm="r", nonce="1"'))
    with pytest.raises(StopIteration):
        flow.send(challenge_response(retry, 401, 'Digest realm="s", nonce="2"'))


def test_auth_flow_does_not_answer_a_rejected_password_again() -> None:
    request = make_request()
    flow = AuthDigest("alice", "wrong", max_attempts=5).auth_flow(request)
    next(flow)
    proxy = flow.send(challenge_response(request, 407, 'Digest realm="r", nonce="1"'))
    retry = flow.send(challenge_response(proxy, 401, 'Digest realm="r", nonce="2"'))
    assert "Authorization" in retry.headers  # 407 then 401 is not a rejection
    with pytest.raises(StopIteration):
        flow.send(challenge_response(retry, 401, 'Digest realm="r", nonce="3"'))


def test_auth_flow_stale_gets_extra_retry_and_nc_counts() -> None:
    auth = AuthDigest("alice", "pw", max_attempts=1)
    request = make_request()
    flow = auth.auth_flow(request)
    next(flow)
    first = flow.send(challenge_response(request, 401, 'Digest realm="r", nonce="1"'))
    second = flow.send(
        challenge_response(
            first, 401, 'Digest realm="r", nonce="2", qop="auth", stale=true'
        )
    )
    assert DigestCredentials.parse(second.headers["Authorization"]).nonce == "2"
    # Same nonce again on a later request: nc advances.
    again = auth.authorize(make_request(), DigestChallenge("r", "2", qop=("auth",)))
    assert DigestCredentials.parse(again.headers["Authorization"]).nc == 2


def test_server_round_trip() -> None:
    server = DigestServer(
        "example.com",
        lambda user, realm: "pw" if user == "alice" else None,
        secret=b"k" * 32,
    )
    request = make_request()
    assert server.verify(request, now=1000) is None
    rejection = server.challenge_response(request, now=1000)
    assert rejection.status_code == 401

    flow = AuthDigest("alice", "pw").auth_flow(request)
    next(flow)
    retry = flow.send(rejection)
    assert server.verify(retry, now=1010) == "alice"
    # Wrong password, wrong realm user and expired nonce all fail.
    bad = AuthDigest("alice", "nope").authorize(
        request, DigestChallenge.parse(rejection.headers["WWW-Authenticate"])
    )
    assert server.verify(bad, now=1010) is None
    assert server.verify(retry, now=1000 + 301) is None
    stale = server.challenge_response(retry, now=1000 + 301)
    assert DigestChallenge.parse(stale.headers["WWW-Authenticate"]).stale


@pytest.mark.parametrize(
    ("uri", "accepted"),
    [
        ("sip:example.com", True),
        ("SIP:EXAMPLE.com", True),  # equal as SIP URIs
        ("sip:other.example.com", False),
        ("not a uri", False),
    ],
)
def test_server_checks_the_uri_of_the_credentials(uri: str, accepted: bool) -> None:
    """Issue 28: a response made for another Request-URI is refused."""
    server = DigestServer("r", lambda user, realm: "pw", secret=b"k" * 32)
    challenge = server.challenge(now=5)
    response = compute_response(
        challenge,
        method="REGISTER",
        uri=uri,
        username="alice",
        password="pw",
        cnonce="c",
        nc=1,
        qop="auth",
    )
    request = make_request(
        Authorization=f'Digest username="alice", realm="r", nonce="{challenge.nonce}", '
        f'uri="{uri}", response="{response}", algorithm=SHA-256, '
        'qop=auth, nc=00000001, cnonce="c"'
    )
    assert request.uri.to_wire() == "sip:example.com"
    assert server.verify(request, now=5) == ("alice" if accepted else None)


def test_server_rejects_forged_nonce() -> None:
    server = DigestServer("r", lambda user, realm: "pw", secret=b"a" * 32)
    other = DigestServer("r", lambda user, realm: "pw", secret=b"b" * 32)
    request = make_request()
    retry = AuthDigest("alice", "pw").authorize(request, other.challenge(now=1000))
    assert server.verify(retry, now=1000) is None
    rejection = server.challenge_response(retry, now=1000)
    assert not DigestChallenge.parse(rejection.headers["WWW-Authenticate"]).stale


def test_server_proxy_mode() -> None:
    server = DigestServer("r", lambda user, realm: "pw", secret=b"k" * 32)
    request = make_request()
    rejection = server.challenge_response(request, now=5, proxy=True)
    assert rejection.status_code == 407
    flow = AuthDigest("alice", "pw").auth_flow(request)
    next(flow)
    retry = flow.send(rejection)
    assert server.verify(retry, now=5, proxy=True) == "alice"
    assert server.verify(retry, now=5) is None


def test_server_requires_qop() -> None:
    server = DigestServer("r", lambda user, realm: "pw", secret=b"k" * 32)
    challenge = server.challenge(now=5)
    downgraded = DigestChallenge(challenge.realm, challenge.nonce, challenge.algorithm)
    request = AuthDigest("alice", "pw").authorize(make_request(), downgraded)
    assert server.verify(request, now=5) is None


def test_server_rejects_unknown_algorithm() -> None:
    with pytest.raises(ValueError):
        DigestServer("r", lambda user, realm: None, algorithm="SHA-1")


# Issue 27: non-ASCII text from a peer must never raise TypeError.


def test_client_hashes_non_ascii_challenge_as_utf8() -> None:
    header = 'Digest realm="ré", nonce="nö", opaque="öp", qop="auth"'
    request = make_request()
    response = challenge_response(request, 401, header)
    retry = AuthDigest("alice", "pw").authorize(request, response)
    credentials = DigestCredentials.parse(retry.headers["Authorization"])
    assert (credentials.realm, credentials.nonce, credentials.opaque) == (
        "ré",
        "nö",
        "öp",
    )
    assert credentials.response == compute_response(
        DigestChallenge.parse(header),
        method="REGISTER",
        uri="sip:example.com",
        username="alice",
        password="pw",
        cnonce=credentials.cnonce,
        nc=1,
        qop="auth",
    )


@pytest.mark.parametrize("field", ["response", "nonce", "nonce-signature"])
def test_server_fails_non_ascii_credentials_without_raising(field: str) -> None:
    server = DigestServer("r", lambda user, realm: "pw", secret=b"k" * 32)
    nonce = server.challenge(now=5).nonce
    values = {"nonce": nonce, "response": "0" * 64}
    if field == "nonce-signature":
        values["nonce"] = nonce.rsplit(".", 1)[0] + ".é"
    else:
        values[field] = "é"
    request = make_request(
        Authorization=f'Digest username="a", realm="r", nonce="{values["nonce"]}", '
        f'uri="sip:x", response="{values["response"]}", algorithm=SHA-256, '
        'qop=auth, nc=00000001, cnonce="c"'
    )
    assert server.verify(request, now=5) is None
    assert server.challenge_response(request, now=5).status_code == 401
