"""Check fixed ECC 200 matrices and decode the full label alphabet independently."""

import random
import string
from decimal import Decimal
from xml.etree import ElementTree

import pytest
import zxingcpp
from PIL import Image

from specimens.datamatrix import encode
from specimens.labels import DATA_MATRIX, MATRIX_QUIET_MODULES, LabelStock, label_symbol


# Reference matrices from the ZXing-C++ encoder for codes it encodes in ASCII mode.
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (
            "A",
            """
            1010101010
            1101100011
            1000110100
            1001101011
            1001010000
            1001001011
            1101001100
            1100111101
            1100001000
            1111111111
            """,
        ),
        (
            "ab",
            """
            1010101010
            1010011101
            1100000110
            1011100011
            1011100100
            1011100011
            1100101100
            1111001101
            1100001010
            1111111111
            """,
        ),
        (
            "1234",
            """
            1010101010
            1100011111
            1100100010
            1100000101
            1101101000
            1001010111
            1000101000
            1111010011
            1000000110
            1111111111
            """,
        ),
    ],
)
def test_reference_matrices(code, expected):
    assert ["".join(str(int(cell)) for cell in row) for row in encode(code)] == expected.split()


def test_decode_printable_ascii_with_label_quiet_zone():
    rng = random.Random(42)
    alphabet = string.ascii_letters + string.digits + string.punctuation + " "
    codes = [
        *string.punctuation,
        " ",
        " Ab 19 ! ",
        "VP-000123",
        "SYN-RACK-02",
        "0123456789" * 3 + "01",
        *("a" * length for length in range(1, 33)),
        *("".join(rng.choices(alphabet, k=rng.randint(1, 32))) for _ in range(2_000)),
    ]
    # Oversized stock isolates the encoder and symbol geometry from the text fit check.
    stock = LabelStock("SYN", 1, Decimal(100), Decimal(100))
    scale = 5
    quiet = MATRIX_QUIET_MODULES
    assert quiet == 2
    for code in codes:
        # Decode the rectangles sent to the preview and the PDF, including the quiet zone.
        svg = ElementTree.fromstring(label_symbol(code, stock, DATA_MATRIX)["barcode"])
        size = int(svg.attrib["viewBox"].split()[-1])
        assert svg.attrib["viewBox"] == f"0 0 {size} {size}"
        assert svg.attrib["width"] == svg.attrib["height"] == f"{size * Decimal('0.35')}mm"
        assert 10 <= size - 2 * quiet <= 24 and size % 2 == 0
        image = Image.new("L", (size * scale, size * scale), 255)
        for rect in svg.findall("{*}g[@fill='black']/{*}rect"):
            assert rect.attrib["width"] == rect.attrib["height"] == "1"
            x, y = int(rect.attrib["x"]), int(rect.attrib["y"])
            assert quiet <= x < size - quiet and quiet <= y < size - quiet
            image.paste(0, (x * scale, y * scale, (x + 1) * scale, (y + 1) * scale))
        decoded = zxingcpp.read_barcode(image, formats=zxingcpp.BarcodeFormat.DataMatrix)
        assert decoded is not None and decoded.bytes == code.encode("ascii"), repr(code)
