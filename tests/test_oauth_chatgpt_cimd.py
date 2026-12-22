"""ChatGPT's client ID metadata document prefers private_key_jwt but lists none."""

from __future__ import annotations

import pytest

from lifescape.oauth import ClientMetadataError, _metadata_redirects

CLIENT_URL = "https://chatgpt.com/oauth/client-metadata.json"
CALLBACK = "https://chatgpt.com/connector/oauth/abc123"


def _doc(**changes: object) -> dict[str, object]:
    document: dict[str, object] = {
        "client_id": CLIENT_URL,
        "client_name": "ChatGPT",
        "redirect_uris": [CALLBACK],
        "token_endpoint_auth_method": "private_key_jwt",
        "token_endpoint_auth_methods_supported": ["private_key_jwt", "none"],
    }
    document.update(changes)
    return document


def test_chatgpt_document_that_lists_none_is_a_public_client() -> None:
    assert _metadata_redirects(CLIENT_URL, _doc()) == ("ChatGPT", [CALLBACK])


@pytest.mark.parametrize(
    "supported",
    [None, ["private_key_jwt"], "none", []],
    ids=["absent", "no-none", "string", "empty"],
)
def test_document_that_wants_a_secret_and_offers_no_none_is_refused(supported: object) -> None:
    document = _doc(token_endpoint_auth_methods_supported=supported)
    if supported is None:
        del document["token_endpoint_auth_methods_supported"]
    with pytest.raises(ClientMetadataError):
        _metadata_redirects(CLIENT_URL, document)
