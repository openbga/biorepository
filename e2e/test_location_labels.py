"""Print a rack's box codes, use the top bar to find the grid and print a rack as viewer."""

import pytest
from django.core.management import call_command
from django.urls import reverse
from helpers import pdf_pages, pdf_text, pick, read_data_matrix_label, sign_out
from playwright.sync_api import Page, expect

from storage.models import Box, LayoutNode

pytestmark = pytest.mark.django_db(transaction=True)


def test_location_labels_and_box_lookup(page: Page, sign_in_as, tmp_path):
    call_command("seed_demo", full=True, verbosity=0)
    rack = LayoutNode.objects.get(kind="rack", code="R-01")
    codes = list(Box.objects.filter(node=rack).order_by("code").values_list("code", flat=True))
    assert codes
    sign_in_as("technician")
    page.goto(reverse("storage:box-list", query={"node": rack.pk}))
    pick(page.locator('select[name="per_page"]'), "200")
    page.get_by_role("button", name="Show", exact=True).click()
    expect(page.locator('select[name="per_page"]')).to_have_value("200")
    page.get_by_role("checkbox", name="Select all boxes on this page").check()
    page.get_by_role("button", name="Print labels", exact=True).click()

    def download(expected, name):
        expect(page.get_by_role("heading", level=1)).to_have_text("Location labels")
        for code in expected:
            expect(page.get_by_role("img", name="Barcode for " + code, exact=True)).to_be_visible()
        href = page.get_by_role("link", name="Download PDF").get_attribute("href")
        response = page.request.get(href)
        assert response.ok and response.body().startswith(b"%PDF")
        target = tmp_path / name
        target.write_bytes(response.body())
        assert pdf_pages(target) == len(expected)
        assert pdf_text(target).split() == expected
        return target

    download(codes, "boxes.pdf")
    page.get_by_role("navigation", name="Symbol", exact=True).get_by_role(
        "link", name="Data Matrix"
    ).click()
    assert read_data_matrix_label(download(codes, "boxes-data-matrix.pdf")) == codes[0].encode(
        "ascii"
    )
    # At this width the lookup used to cover the end of the Setup menu.
    page.set_viewport_size({"width": 1200, "height": 860})
    lookup = page.get_by_role("searchbox", name="ID or code for a specimen or location")
    expect(lookup).to_be_visible()
    menu = page.locator("#vr-nav-setup").bounding_box()
    field = lookup.bounding_box()
    assert field["x"] >= menu["x"] + menu["width"] or field["y"] >= menu["y"] + menu["height"]
    lookup.fill(codes[0])
    lookup.press("Enter")
    expect(page.locator("#box-grid")).to_be_visible()
    assert page.url.endswith("#box-grid")
    top = page.locator(".vr-topbar").bounding_box()
    path = page.locator(".vr-pathbar").bounding_box()
    assert path["y"] >= top["y"] + top["height"] - 1
    sign_out(page)
    sign_in_as("viewer")
    page.goto(reverse("storage:node-detail", args=[rack.pk]))
    page.get_by_role("link", name="Print label", exact=True).click()
    download([rack.code], "rack.pdf")
    page.get_by_role("navigation", name="Symbol", exact=True).get_by_role(
        "link", name="Data Matrix"
    ).click()
    page.get_by_role("button", name="Page documentation").click()
    help_drawer = page.get_by_role("complementary", name="Page documentation")
    expect(help_drawer.get_by_text("Data Matrix", exact=True)).to_be_visible()
