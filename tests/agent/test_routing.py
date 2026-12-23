import pytest

from sipx import AsyncUserAgent, TransportError


@pytest.fixture
def resolved(monkeypatch) -> list[tuple[str, int]]:
    """What the agent asked to resolve; every name is 192.0.2.7."""
    asked: list[tuple[str, int]] = []

    async def resolve(host: str, port: int) -> tuple[str, int]:
        asked.append((host, port))
        return "192.0.2.7", port

    monkeypatch.setattr("sipx.routing.resolve", resolve)
    return asked


@pytest.mark.parametrize(
    ("uri", "route", "asked"),
    [
        ("sip:bob@example.com", None, ("example.com", 5060)),
        ("sip:bob@example.com:5080", None, ("example.com", 5080)),
        ("sip:bob@example.com;maddr=192.0.2.9", None, ("192.0.2.9", 5060)),
        (
            "sip:bob@example.com",
            "<sip:proxy.example.net;lr>",
            ("proxy.example.net", 5060),
        ),
    ],
)
async def test_destination_is_the_route_or_else_the_request_uri(
    resolved, uri: str, route: str | None, asked: tuple[str, int]
) -> None:
    ua = AsyncUserAgent("sip:alice@example.com")
    headers = [("Route", route)] if route else []
    request = ua.build_request("OPTIONS", uri, headers=headers)
    assert await ua._destination(request) == ("192.0.2.7", asked[1])
    assert resolved == [asked]


@pytest.mark.parametrize(
    ("uri", "options"),
    [
        ("sips:bob@example.com", {}),
        ("sips:bob@example.com", {"outbound_proxy": "sip:192.0.2.1"}),
        ("sip:bob@example.com", {"outbound_proxy": "sips:192.0.2.1"}),
    ],
)
async def test_sips_is_refused_and_never_sent_in_the_clear(
    resolved, uri: str, options: dict
) -> None:
    async with AsyncUserAgent(local_address=("127.0.0.1", 0), **options) as ua:
        with pytest.raises(TransportError, match="sips"):
            await ua.options(uri)
    assert resolved == []
