"""Draw a text as a code that the camera of a phone reads."""

from io import BytesIO

import segno


def draw_qr_code(value: str) -> bytes:
    """Return an SVG. It is dark on light with a quiet edge, whatever the theme of the page is."""
    drawn = BytesIO()
    segno.make_qr(value, error="m").save(
        drawn, kind="svg", scale=8, border=4, dark="#000", light="#fff", xmldecl=False
    )
    return drawn.getvalue()
