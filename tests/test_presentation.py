"""The public brochure is served without intercepting the protected workspace."""

import json
import re
from html import unescape
from pathlib import Path
from urllib.parse import urljoin

import pytest
from django.conf import settings as django_settings

PRESENTATION = Path(django_settings.WHITENOISE_ROOT) / "about"
PUBLISHED_URL = "https://openbga.github.io/biorepository/"


# Closing a streamed file runs Django's connection clean-up, which may touch a connection left
# open by an earlier test, so database access is allowed although nothing here queries it.
@pytest.mark.django_db
@pytest.mark.parametrize("debug", [True, False])
def test_public_presentation_and_assets_are_served_by_whitenoise(client, settings, debug):
    settings.DEBUG = debug
    settings.SECURE_SSL_REDIRECT = False
    response = client.get("/about/")
    assert response.status_code == 200
    html = b"".join(response.streaming_content).decode()
    assert "OpenBGA Biorepository" in html and "AGPL-3.0-only" in html
    assert 'href="https://bgasoft.com"' in html
    assert "compliant" not in html.lower()  # "supports", never a compliance claim
    assert 'href="https://github.com/openbga/biorepository"' in html
    for path, content_type in (
        ("/about/assets/site.css", "text/css"),
        ("/about/assets/mark.svg", "image/svg+xml"),
        ("/about/assets/og.png", "image/png"),
    ):
        asset = client.get(path)
        assert asset.status_code == 200
        assert asset["Content-Type"].startswith(content_type)
        asset.close()


@pytest.mark.django_db
def test_static_files_are_same_origin_only_and_cannot_be_framed(client):
    for path in ("/about/", "/about/assets/site.css"):
        response = client.get(path)
        assert response["X-Frame-Options"] == "DENY"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert "Access-Control-Allow-Origin" not in response
        response.close()


def test_presentation_references_exactly_the_assets_it_ships():
    """The page is also published as a static site, where a missing file fails silently."""
    html = (PRESENTATION / "index.html").read_text()
    referenced = set(re.findall(r'(?:src|href)="(assets/[^"]+)"', html))
    for srcset in re.findall(r'srcset="([^"]+)"', html):
        referenced.update(candidate.split()[0] for candidate in srcset.split(","))
    # The link-preview image must be an absolute URL, so it points at the published copy.
    referenced.update(
        url.removeprefix(PUBLISHED_URL)
        for url in re.findall(r'property="og:image" content="([^"]+)"', html)
    )
    shipped = {
        path.relative_to(PRESENTATION).as_posix()
        for path in (PRESENTATION / "assets").iterdir()
        if path.is_file()
    }
    assert referenced == shipped


def test_structured_data_parses_and_repeats_the_visible_description():
    """Search engines read the JSON-LD block; it must parse and state what the page states."""
    html = (PRESENTATION / "index.html").read_text()
    (block,) = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    data = json.loads(block)
    (description,) = re.findall(r'<meta name="description" content="([^"]+)">', html)
    assert data["@type"] == "SoftwareApplication"
    assert data["description"] == description
    assert data["url"] == PUBLISHED_URL
    assert data["license"] == "https://www.gnu.org/licenses/agpl-3.0.html"
    assert data["offers"] == {"@type": "Offer", "price": 0, "priceCurrency": "USD"}
    assert data["publisher"]["name"] == "BGASoft"
    assert data["operatingSystem"] and data["applicationCategory"]
    assert data["sameAs"] == ["https://github.com/openbga/biorepository"]
    assert "aggregateRating" not in data and "review" not in data


@pytest.mark.django_db
def test_roadmap_page_is_linked_served_and_self_consistent(client):
    """The roadmap is a second static page: it shares the presentation's assets, and its
    in-page links must resolve because a static site reports neither kind of miss."""
    overview = (PRESENTATION / "index.html").read_text()
    assert 'href="roadmap/"' in overview
    response = client.get("/about/roadmap/")
    assert response.status_code == 200
    html = b"".join(response.streaming_content).decode()
    assert 'href="../"' in html and "AGPL-3.0-only" in html
    assets = set(re.findall(r'(?:src|href)="\.\./(assets/[^"]+)"', html))
    assert assets and all((PRESENTATION / asset).is_file() for asset in assets)
    # Duplicate IDs can send a valid map link to an earlier card.
    ids = re.findall(r'\sid="([^"]+)"', html)
    roadmap_ids = set(ids)
    assert len(roadmap_ids) == len(ids)
    # The two pages link to individual milestones and their corresponding screenshots.
    overview_ids = set(re.findall(r'\bid="([^"]+)"', overview))
    anchors = set(re.findall(r'href="#([^"]+)"', html))
    assert anchors and anchors <= roadmap_ids
    assert set(re.findall(r'href="roadmap/#([^"]+)"', overview)) <= roadmap_ids
    assert set(re.findall(r'href="\.\./#([^"]+)"', html)) <= overview_ids
    # A working anchor can still put a planned item in the Built group or vice versa.
    groups = re.findall(r'<div class="route-group group-(\w+)">(.*?)</div>', html, re.S)
    assert groups
    product = (django_settings.BASE_DIR / "docs" / "product.md").read_text()
    # A restored Next link can still carry the copied label of another section.
    (navigation,) = re.findall(r'<nav class="site-nav".*?</nav>', html, re.S)
    assert re.findall(r'href="#([^"]+)"[^>]*>(.*?)</a>', navigation, re.S) == [
        (status, status.capitalize()) for status, _ in groups
    ]
    for status, group in groups:
        nodes = re.findall(r'class="node" id="([^"]+)"', group)
        # A copied map link can still say Built after its destination changes to Next.
        ((target, label),) = re.findall(
            r'<a class="status [^>]*href="#([^"]+)"[^>]*>(.*?)</a>', group, re.S
        )
        assert target == status
        expected = f"Built {len(nodes)}" if status == "built" else status.capitalize()
        assert re.sub(r"<[^>]+>", "", label).strip() == expected
        section = re.search(rf'<section [^>]*id="{status}".*?</section>', html, re.S)
        assert section and nodes
        # A copied status badge can still say Built above a planned feature.
        (badge,) = re.findall(r'<p class="status [^"]+">(.*?)</p>', section[0], re.S)
        assert re.sub(r"<[^>]+>", "", badge).strip() == status.capitalize()
        # A copied section can still announce the previous group's heading.
        (heading,) = re.findall(r'<h2 id="([^"]+)"', section[0])
        assert f'aria-labelledby="{heading}"' in section[0].partition(">")[0]
        assert nodes == re.findall(r'class="back-to-map" href="#([^"]+)"', section[0])
        # A copied map link can still resolve while opening the previous milestone.
        targets = re.findall(r'class="node" [^>]*href="#([^"]+)"', group)
        assert targets == [node.removeprefix("n-") for node in nodes]
        # A copied link can point screen readers to the previous milestone's description.
        tips = [f"tip-{target}" for target in targets]
        assert re.findall(r'aria-describedby="([^"]+)"', group) == tips
        assert re.findall(r'class="tip" id="([^"]+)"', group) == tips
        # The hover and focus handler reads the description inside the link itself.
        links = re.findall(r'<a class="node" .*?</a>', group, re.S)
        for link, tip in zip(links, tips, strict=True):
            assert re.search(rf'class="tip" id="{re.escape(tip)}"[^>]*>\s*[^\s<]', link)
            # Narrow screens hide tooltips, so each label needs text beyond its number.
            label = re.sub(r'<span class="node-num">[^<]+</span>', "", link)
            assert re.search(r'class="node-label">\s*[^\s<]', label)
        if status == "next":
            # A Next link must land on its card, even if another section has a valid target.
            assert re.findall(r'class="next-card" id="([^"]+)"', section[0]) == targets
            # A copied card can keep the previous proposal's title even after renumbering.
            numbers = re.findall(r'class="node-num">([^<]+)', group)
            cards = re.findall(r"<h3>(\d+(?:\.\d+)*) · ([^<]+)</h3>", section[0])
            assert [number for number, _ in cards] == numbers
            for number, title in cards:
                title = unescape(title)
                assert f"#### {number} {title}" in product.splitlines()
                # Renumbering a previous proposal can leave its title in the milestone table.
                assert f"| {number}. {title} |" in product
            # A relative /blob/... link has the right heading but breaks on the public site.
            product_url = "https://github.com/openbga/biorepository/blob/develop/docs/product.md"
            linked = re.findall(rf'href="{re.escape(product_url)}#(\d+)-', section[0])
            assert linked == [number.replace(".", "") for number in numbers]

    # Moving a milestone from Next can leave the Built count and range one item behind.
    built = dict(groups)["built"]
    built_numbers = re.findall(r'class="node-num">([^<]+)', built)
    assert f'class="zone-count">{len(built_numbers)}</span>' in built
    assert f"through {built_numbers[-1]}</span>" in built

    # Next can disappear from both the map and its detail section while still in the plan.
    planned = re.findall(r"^\| (\d+(?:\.\d+)*)\. .* \| Next \|$", product, re.M)
    next_group = dict(groups).get("next", "")
    assert re.findall(r'class="node-num">([^<]+)', next_group) == planned
    # A proposal must not also appear among the milestones marked Built.
    assert set(built_numbers).isdisjoint(planned)
    # Each proposal needs its own acceptance example before it moves to Built.
    for number in planned:
        section = re.search(rf"^#### {re.escape(number)} .*?(?=^#|\Z)", product, re.M | re.S)
        assert section and "**Done means.**" in section[0]
        # A cited test can move or be renamed while its file still exists.
        for label, source in re.findall(r"\[([^\]]*)\]\((\.\./[^)#]+\.py)\)", section[0]):
            path = django_settings.BASE_DIR / "docs" / source
            assert path.is_file(), source
            if match := re.fullmatch(r"`(test_\w+)`", label):
                assert f"def {match[1]}(" in path.read_text(), label


def test_roadmap_requirements_links_match_product_headings():
    roadmap = (PRESENTATION / "roadmap" / "index.html").read_text()
    product = (django_settings.BASE_DIR / "docs" / "product.md").read_text()
    linked_sections = set(re.findall(r'/docs/product\.md#([^"]+)', roadmap))
    # Requirements can also point back to earlier milestones in the same document.
    cross_references = set(re.findall(r"\]\(#([^)]+)\)", product))
    headings = re.findall(r"^#{1,6} (.+)$", product, re.M)
    anchors = {re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-") for heading in headings}
    assert linked_sections and linked_sections <= anchors
    assert cross_references <= anchors


@pytest.mark.parametrize("path", ["/about", "/about/index.html"])
def test_presentation_redirects_to_its_directory_url(client, path):
    response = client.get(path)
    assert response.status_code == 302
    assert urljoin(path, response["Location"]) == "/about/"


def test_public_presentation_does_not_replace_the_authenticated_workspace(client):
    for path in ("/", "/repository/record-retention/", "/repository/announcements/"):
        response = client.get(path)
        assert response.status_code == 302
        assert response["Location"].startswith("/accounts/login/")
