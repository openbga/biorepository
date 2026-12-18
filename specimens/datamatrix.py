"""Encode printable ASCII label codes as square, single-region Data Matrix ECC 200."""

from functools import cache

# Symbol size, data codewords, error correction codewords.
_SYMBOLS = (
    (10, 3, 5),
    (12, 5, 7),
    (14, 8, 10),
    (16, 12, 12),
    (18, 18, 14),
    (20, 22, 18),
    (22, 30, 20),
    (24, 36, 24),
)
_UTAH = ((-2, -2), (-2, -1), (-1, -2), (-1, -1), (-1, 0), (0, -2), (0, -1), (0, 0))

# The corner patterns use negative coordinates as offsets from the bottom or right edge.
_CORNER_1 = ((-1, 0), (-1, 1), (-1, 2), (0, -2), (0, -1), (1, -1), (2, -1), (3, -1))
_CORNER_2 = ((-3, 0), (-2, 0), (-1, 0), (0, -4), (0, -3), (0, -2), (0, -1), (1, -1))
_CORNER_3 = ((-3, 0), (-2, 0), (-1, 0), (0, -2), (0, -1), (1, -1), (2, -1), (3, -1))
_CORNER_4 = ((-1, 0), (-1, -1), (0, -3), (0, -2), (0, -1), (1, -3), (1, -2), (1, -1))


def _ascii_codewords(code):
    offset = 0
    while offset < len(code):
        pair = code[offset : offset + 2]
        if len(pair) == 2 and pair.isdigit():
            yield 130 + int(pair)
            offset += 2
        else:
            yield ord(code[offset]) + 1
            offset += 1


def _multiply(left, right):
    """Multiply field elements in GF(256) modulo x^8 + x^5 + x^3 + x^2 + 1."""
    product = 0
    while right:
        if right & 1:
            product ^= left
        right >>= 1
        left <<= 1
        if left & 0x100:
            left ^= 0x12D
    return product


@cache
def _generator(degree):
    coefficients = [1]
    root = 1
    for _ in range(degree):
        root = _multiply(root, 2)
        expanded = [*coefficients, 0]
        for index, coefficient in enumerate(coefficients, start=1):
            expanded[index] ^= _multiply(coefficient, root)
        coefficients = expanded
    return coefficients


def _add_error_correction(data, degree):
    remainder = [*data, *([0] * degree)]
    generator = _generator(degree)
    for offset in range(len(data)):
        leading = remainder[offset]
        for index, coefficient in enumerate(generator[1:], start=offset + 1):
            remainder[index] ^= _multiply(coefficient, leading)
    return [*data, *remainder[-degree:]]


def _place_codewords(size, codewords):
    """Place each octet on alternating diagonals in the interior of the finder pattern."""
    cells = [[None] * size for _ in range(size)]
    words = iter(codewords)
    wrap = 4 - ((size + 4) % 8)

    def place(coordinates):
        word = next(words)
        for bit, (row, col) in enumerate(coordinates):
            cells[row][col] = bool(word & (128 >> bit))

    def utah(row, col):
        for dy, dx in _UTAH:
            y, x = row + dy, col + dx
            # Wrapping a coordinate across an edge shifts the other coordinate.
            if y < 0:
                y += size
                x += wrap
            if x < 0:
                x += size
                y += wrap
            yield y, x

    corners = {(size, 0): _CORNER_1}
    if size % 4:
        corners[size - 2, 0] = _CORNER_2
    elif size % 8 == 4:
        corners[size - 2, 0] = _CORNER_3
    else:
        corners[size + 4, 2] = _CORNER_4

    row, col = 4, 0
    while row < size or col < size:
        if (row, col) in corners:
            place(corners[row, col])
        while row >= 0 and col < size:
            if row < size and col >= 0 and cells[row][col] is None:
                place(utah(row, col))
            row, col = row - 2, col + 2
        row, col = row + 1, col + 3

        while row < size and col >= 0:
            if row >= 0 and col < size and cells[row][col] is None:
                place(utah(row, col))
            row, col = row + 2, col - 2
        row, col = row + 3, col + 1

    if cells[-1][-1] is None:
        cells[-1][-1] = cells[-2][-2] = True
        cells[-1][-2] = cells[-2][-1] = False
    return cells


def encode(code):
    """Return rows of dark/light modules, including the finder pattern."""
    if not 1 <= len(code) <= 32 or not all(32 <= ord(char) <= 126 for char in code):
        raise ValueError("Expected 1 to 32 printable ASCII characters.")
    data = list(_ascii_codewords(code))
    size, capacity, degree = next(symbol for symbol in _SYMBOLS if len(data) <= symbol[1])
    if len(data) < capacity:
        data.append(129)
    while len(data) < capacity:
        # After the first pad, randomize by the 1-based codeword position.
        position = len(data) + 1
        pad = 130 + (149 * position) % 253
        data.append(pad - 254 if pad > 254 else pad)
    cells = _place_codewords(size - 2, _add_error_correction(data, degree))

    # Solid left and bottom edges, alternating top and right edges.
    return (
        [col % 2 == 0 for col in range(size)],
        *([True, *row, index % 2 == 0] for index, row in enumerate(cells)),
        [True] * size,
    )
