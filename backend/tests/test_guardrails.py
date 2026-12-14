import httpx
import pytest

from app.guardrails.input_guard import sanitize_pii
from app.guardrails.context_sanitizer import readable_excerpt, select_relevant_sections
from app.guardrails.output_validator import validate_output_answer
from app.retrieval import web_search_tool


@pytest.mark.parametrize(
    "number, marker",
    [
        ("1234 5678 9012", "[REDACTED_AADHAAR_OR_ACCOUNT]"),
        ("1234 5678 9012 3456", "[REDACTED_CARD_NUMBER]"),
        ("1234-5678-9012-3456", "[REDACTED_CARD_NUMBER]"),
        ("1234567890123456789", "[REDACTED_CARD_NUMBER]"),
    ],
)
def test_number_redaction_consumes_the_entire_identifier(number, marker):
    assert sanitize_pii(f"Number: {number}.") == (f"Number: {marker}.", True)


def test_unverified_bank_page_is_replaced_and_citation_is_preserved():
    source = "https://www.au.bank.in/loans-faq"
    answer = f"See {source} or https://www.au.bank.in/unverified-test-path."
    assert validate_output_answer(answer, [], [], citation_urls=[source]) == (
        f"See {source} or https://www.au.bank.in."
    )


def test_excerpts_remove_scrape_labels_and_menu_links():
    text = "[Page: AU Bank | Section: Overview]\n\nQuick links\n\n-------\n\nApply now\n\n"
    text += "AU Bank began its banking operations in April 2017."
    assert readable_excerpt(text) == "AU Bank began its banking operations in April 2017."


def test_web_search_uses_documented_client_and_only_bank_results(monkeypatch):
    class SearchProvider:
        def __init__(self, timeout):
            assert timeout == 4

        def text(self, query, max_results, backend):
            assert query == "site:au.bank.in savings"
            assert max_results == 4
            assert backend == "startpage"
            return [
                {"href": "https://www.au.bank.in/", "title": "Bank", "body": "Unverified search snippet"},
                {"href": "https://www.au.bank.in/redirect", "title": "Redirect"},
                {"href": "https://example.invalid/au.bank.in", "title": "Test", "body": "Other result"},
            ]

    def serve(request):
        assert request.url.host == "www.au.bank.in"
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "https://example.invalid/"})
        return httpx.Response(200, headers={"content-type": "text/html"},
                              text="<main><p>Official AU savings account page.</p></main>")

    client_type = httpx.Client
    monkeypatch.setattr(web_search_tool.settings, "GROQ_API_KEY", None)
    monkeypatch.setattr(web_search_tool, "DDGS", SearchProvider)
    monkeypatch.setattr(web_search_tool.httpx, "Client",
                        lambda **kwargs: client_type(transport=httpx.MockTransport(serve), **kwargs))
    hits = web_search_tool.AUBankWebFallback().search("savings")
    assert [hit.url for hit in hits] == ["https://www.au.bank.in/"]
    assert hits[0].snippet == "Official AU savings account page."


def test_retrieval_keeps_eligibility_after_long_marketing_copy():
    full_text = "### Benefits\n" + ("Earn points for shopping every day. " * 100)
    full_text += "\n### Eligibility\nChildren under 18 may apply for this savings account."
    selected = select_relevant_sections(full_text, "kids savings eligibility under 18")
    assert "Children under 18 may apply" in selected[:400]
