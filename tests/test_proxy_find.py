"""The proxy address is found in what the institution gives, and only saved after the person chooses it."""
import httpx
import pytest

from litsynth import setup_cmd
from litsynth.tools import proxy_find

PAC = """function FindProxyForURL(url, host) {
  if (isPlainHostName(host)) return "DIRECT";
  return "PROXY proxy.example.edu:3128; DIRECT";  // see http://help.example.edu:80
}"""


@pytest.mark.parametrize("text,want", [("proxy.example.edu:3128", "proxy.example.edu:3128"), ("http://10.0.0.5:8080/", "10.0.0.5:8080"),
                                       ("http://www.example.edu/proxy.pac", ""), ("http://proxy.example.edu/page", ""), ("proxy", "")])
def test_address(text, want):
    assert proxy_find.address(text) == want


@pytest.mark.parametrize("text", ["Servidor proxy: proxy.example.edu\nPorta: 3128", "Address proxy.example.edu, Port 3128",
                                  "configure proxy.example.edu:3128 in your browser", PAC])
def test_instructions_in_text(text):
    assert proxy_find.in_text(text) == ["proxy.example.edu:3128"]


def test_ordinary_text_gives_nothing():
    assert not proxy_find.in_text("Open at 08:30. Write to help@example.edu. Local test at 127.0.0.1:8080, www.example.edu:1234.")


def pages(monkeypatch, served):
    def http(source, method, url, **kw):
        status, body = served.get(url, (404, ""))
        return httpx.Response(status, text=body, request=httpx.Request(method, url))

    monkeypatch.setattr(proxy_find, "http", http)


def test_page_that_links_the_configuration_file(monkeypatch):
    pages(monkeypatch, {"https://lib.example.edu/remote": (200, '<p>Use <a href="/files/auto.pac">this file</a></p>'),
                        "https://lib.example.edu/files/auto.pac": (200, PAC)})
    found, notes = proxy_find.discover("https://lib.example.edu/remote")
    assert [h for h, _ in found] == ["proxy.example.edu:3128"] and "auto.pac" in found[0][1] and not notes


def test_unreachable_link_and_ezproxy_are_explained(monkeypatch):
    pages(monkeypatch, {})
    found, notes = proxy_find.discover("https://example.idm.oclc.org/login?url=x")
    assert not found and any("could not open" in n for n in notes) and any("EZproxy" in n for n in notes)


def test_file_with_instructions(tmp_path):
    doc = tmp_path / "proxy.html"
    doc.write_text("<ul><li>Host: proxy.example.edu</li><li>Porta: 3128</li></ul>")
    assert proxy_find.discover(str(doc))[0][0][0] == "proxy.example.edu:3128"


def dialog(*answers):
    left, said = list(answers), []
    return (lambda prompt: left.pop(0)), said.append, said


def test_setup_asks_before_using_what_it_found():
    ask, say, said = dialog("Servidor proxy: proxy.example.edu", "Porta: 3128", "", "1")
    assert setup_cmd.ask_proxy("Proxy?", ask, say) == "proxy.example.edu:3128"
    assert any("password will be sent" in line for line in said)
    ask, say, _ = dialog("proxy.example.edu:3128 in the browser", "", "", "")
    assert setup_cmd.ask_proxy("Proxy?", ask, say) == ""  # none chosen, then skipped
