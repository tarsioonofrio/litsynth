"""DBLP publication search uses its public API and stops on rate limits or access denials."""
import httpx
import pytest

from litsynth.tools.search import dblp
from litsynth.study import search


def _response(payload, status=200, headers=None):
    return httpx.Response(status, json=payload, headers=headers, request=httpx.Request("GET", dblp.URL))


def test_page_maps_metadata_and_paginates(monkeypatch):
    calls = []
    payload = {"result": {"hits": {"@total": "102", "hit": [
        {"info": {"title": "A paper", "year": "2024", "doi": "10.1/a", "venue": "Conf", "authors": {
            "author": [{"text": "Jane Doe"}, {"text": "A. One"}]}}}
    ]}}}
    monkeypatch.setattr(dblp, "throttle", lambda *a: None)
    monkeypatch.setattr(dblp, "http", lambda *a, **kw: calls.append((a, kw)) or _response(payload))

    items, total, next_pos = search.PAGES["dblp"]("(softmax|accelerator) fpga", 100)

    assert total == 102 and next_pos == 101
    assert items == [{"title": "A paper", "doi": "10.1/a", "year": 2024, "venue": "Conf", "abstract": "",
                      "arxiv_id": None, "source": "dblp", "authors": "Jane Doe; A. One"}]
    assert calls[0][1]["params"] == {"q": "(softmax|accelerator) fpga", "format": "json", "h": 100, "f": 100, "c": 0}


@pytest.mark.parametrize("status", [403, 418, 429])
def test_denials_and_rate_limits_stop_without_retry(monkeypatch, status):
    calls = []
    monkeypatch.setattr(dblp, "throttle", lambda *a: None)
    monkeypatch.setattr(dblp, "http", lambda *a, **kw: calls.append(1) or _response({}, status, {"Retry-After": "12"}))

    with pytest.raises(RuntimeError, match="stopped|no retry"):
        dblp.page("fpga")

    assert len(calls) == 1


def test_query_conversion_for_dblp():
    from litsynth.study import querystring

    assert querystring.convert('("softmax" OR accelerator) AND fpga', "dblp") == "(softmax|accelerator) fpga"
    assert querystring.convert('"neuromorphic computing"', "dblp") is None
    assert querystring.convert("softmax AND NOT fpga", "dblp") is None
