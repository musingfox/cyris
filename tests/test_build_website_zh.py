"""The website's Chinese pages, built from the English ones (scripts/build_website_zh.py)."""

import importlib.util
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SPEC = importlib.util.spec_from_file_location(
    "build_website_zh", Path(__file__).resolve().parents[1] / "scripts/build_website_zh.py"
)
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)
localize, WEBSITE = build.localize, build.WEBSITE


def test_an_elements_chinese_replaces_all_it_holds() -> None:
    page = '<p><span data-zh="去 &lt;b&gt;這裡&lt;/b&gt;">Go <span>here</span></span> now</p>'

    assert localize(page) == "<p><span>去 <b>這裡</b></span> now</p>"


def test_an_attributes_chinese_replaces_it() -> None:
    page = '<meta name="description" data-zh-content="中文" content="English">'

    assert localize(page) == '<meta name="description" content="中文">'


def test_site_links_move_under_the_chinese_pages_unless_the_page_says_where() -> None:
    page = (
        '<a href="/mcp/">x</a><a href="/#ways">x</a><a href="#top">x</a><link href="/assets/a.svg">'
        '<a href="https://example.com/">x</a><a href="/zh-Hant/" data-zh-href="/">x</a>'
        '<p data-zh="&lt;a href=&quot;/mcp/&quot;&gt;y&lt;/a&gt;">x</p>'
    )

    assert re.findall(r'href="([^"]*)"', localize(page)) == [
        "/zh-Hant/mcp/",
        "/zh-Hant/#ways",
        "#top",
        "/assets/a.svg",
        "https://example.com/",
        "/",
        "/zh-Hant/mcp/",
    ]


@pytest.mark.parametrize(
    "page", ['<p data-zh="中文">never closed', '<p data-zh-title="中文">no title</p>']
)
def test_a_page_it_cannot_translate_is_refused(page: str) -> None:
    with pytest.raises(ValueError, match="data-zh"):
        localize(page)


@pytest.mark.parametrize("name", build.PAGES)
def test_each_page_and_its_chinese_name_each_other(name: str) -> None:
    english = (WEBSITE / name).read_text(encoding="utf-8")
    chinese = localize(english)
    path = name.removesuffix("index.html")
    urls = {
        "en": f"https://readcyris.com/{path}",
        "zh-Hant": f"https://readcyris.com/zh-Hant/{path}",
    }
    sitemap = (WEBSITE / "sitemap.xml").read_text(encoding="utf-8")

    assert "data-zh" not in re.sub(r"<script>.*?</script>", "", chinese, flags=re.DOTALL)
    for language, page in (("en", english), ("zh-Hant", chinese)):
        assert re.findall(r'<html lang="([^"]+)"', page) == [language]
        assert re.findall(r'rel="canonical" href="([^"]+)"', page) == [urls[language]]
        alternates = re.findall(r'rel="alternate" hreflang="([^"]+)" href="([^"]+)"', page)
        assert dict(alternates) == {**urls, "x-default": urls["en"]}
        assert f"<loc>{urls[language]}</loc>" in sitemap


def test_the_build_writes_each_page_under_zh_hant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in build.PAGES:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text('<p data-zh="中文">English</p>', encoding="utf-8")
    monkeypatch.setattr(build, "WEBSITE", tmp_path)

    build.main()

    for name in build.PAGES:
        assert (tmp_path / "zh-Hant" / name).read_text(encoding="utf-8") == "<p>中文</p>"
