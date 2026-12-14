import httpx
import pytest

from app.retrieval import web_search_tool as web


AU = "https://www.au.bank.in/personal-banking/savings-account"


def browser_result(*pages):
    return httpx.Response(200, request=httpx.Request("POST", "https://api.groq.com"), json={
        "choices": [{"message": {
            "content": "Generated summary must never be returned.",
            "executed_tools": [
                {"name": "browser.search", "search_results": {"results": [
                    {"url": AU, "content": "Unverified savings snippet."}
                ]}},
                {"name": "browser.open", "search_results": {"results": list(pages)}},
            ],
        }}],
    })


@pytest.fixture
def fallback(monkeypatch):
    monkeypatch.setattr(web.settings, "GROQ_API_KEY", "fixture")
    monkeypatch.setattr(web, "DDGS", None)
    return web.AUBankWebFallback()


def test_only_opened_au_pages(fallback, monkeypatch):
    page = {"url": AU, "content": "L0: \nL1: URL: " + AU + "\nL2: # Savings account\nL3: Original text"}
    def respond(url, **kwargs):
        assert kwargs["json"]["tools"] == [{"type": "browser_search"}]
        assert set(kwargs["json"]["search_settings"]["include_domains"]) == set(web.AU_BANK_DOMAINS)
        return browser_result(
            {"url": "https://au.bank.in.invalid", "content": "Savings account"},
            {"url": AU, "content": "Just a moment... Savings"},
            {"url": AU, "content": "Unrelated loan information"},
            page, page,
        )
    monkeypatch.setattr(web.httpx, "post", respond)
    hits = fallback.search("savings")
    assert len(hits) == 1
    assert hits[0].url == AU
    assert hits[0].snippet == "# Savings account\nOriginal text"


def test_blocked_browser_then_verification_page(fallback, monkeypatch):
    class DDGS:
        def __init__(self, timeout):
            pass

        def text(self, *args, **kwargs):
            return [{"href": AU}]

    client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, headers={"content-type": "text/html"}, text="Just a moment... Savings account"))
    monkeypatch.setattr(web, "DDGS", DDGS)
    monkeypatch.setattr(web.httpx, "Client", lambda **kw: client(transport=transport, **kw))
    monkeypatch.setattr(web.httpx, "post", lambda *a, **kw: browser_result())
    assert fallback.search("savings") == []


@pytest.mark.parametrize("query", ["OTP is 123456", "a@example.com", "9876543210", ""])
def test_sensitive_query_no_network(fallback, monkeypatch, query):
    monkeypatch.setattr(web.httpx, "post", lambda *a, **kw: pytest.fail("Unexpected call"))
    assert fallback.search(query) == []


def test_no_fabricated_evidence(fallback, monkeypatch):
    monkeypatch.setattr(web.httpx, "post", lambda *a, **kw: browser_result())
    assert fallback.search("savings") == []
    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("timeout")
    monkeypatch.setattr(web.httpx, "post", timeout)
    assert fallback.search("savings") == []
