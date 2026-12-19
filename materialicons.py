"""A few Material icons, as vector shapes PRISM draws itself (no font, no image files).

PRISM ships with the Python standard library only, so Tk cannot show the Material icon
font or an SVG. Each icon here is a short list of drawing steps on Material's own 24 x 24
grid, in the outlined style the Google Chat cards use (notifier.py names the same icons),
and `app.IconCanvas` draws them at any size in any colour.

A step is (kind, points, filled):

    "line"  - an open line through the points (round ends and joins)
    "poly"  - a closed outline through the points; filled when `filled`
    "oval"  - the ellipse inside the box (x0, y0, x1, y1); filled when `filled`
    "arc"   - the top half of the ellipse inside the box, closed; filled when `filled`

Tk-free, so it is tested without a display.
"""

GRID = 24

_ICONS = {
    # "#": the job ID
    "tag": [("line", [(10, 3), (8, 21)], False), ("line", [(16, 3), (14, 21)], False),
            ("line", [(4, 9), (20, 9)], False), ("line", [(3, 15), (19, 15)], False)],
    # a branch: two nodes on a trunk and one on the branch
    "call_split": [("oval", [(4, 2.5), (9, 7.5)], False), ("oval", [(4, 16.5), (9, 21.5)], False),
                   ("oval", [(15, 6.5), (20, 11.5)], False),
                   ("line", [(6.5, 7.5), (6.5, 16.5)], False),
                   ("line", [(6.5, 15), (8, 12), (12, 10.5), (15, 9.5)], False)],
    "person": [("oval", [(8, 3.5), (16, 11.5)], True),
               ("arc", [(4, 14.5), (20, 30)], True)],
    "description": [("poly", [(6, 2.5), (14, 2.5), (19, 7.5), (19, 21.5), (6, 21.5)], False),
                    ("line", [(14, 2.5), (14, 8), (19, 8)], False),
                    ("line", [(9, 13), (16, 13)], False), ("line", [(9, 17), (16, 17)], False)],
    "folder_off": [("poly", [(3, 6), (10, 6), (12, 8.5), (21, 8.5), (21, 19), (3, 19)], False),
                   ("line", [(3, 3), (21, 21)], False)],
    "assignment": [("poly", [(5, 4.5), (19, 4.5), (19, 21), (5, 21)], False),
                   ("poly", [(9, 2), (15, 2), (15, 6.5), (9, 6.5)], True),
                   ("line", [(8.5, 13.5), (11, 16), (16, 10.5)], False)],
    "rate_review": [("poly", [(3, 3.5), (21, 3.5), (21, 17), (8, 17), (3, 21.5)], False),
                    ("line", [(7, 8), (17, 8)], False), ("line", [(7, 12), (13, 12)], False)],
    "warning": [("poly", [(12, 3), (22, 20.5), (2, 20.5)], False),
                ("line", [(12, 9.5), (12, 14.5)], False),
                ("oval", [(11, 16.5), (13, 18.5)], True)],
    "dns": [("poly", [(3, 4), (21, 4), (21, 10), (3, 10)], False),
            ("poly", [(3, 14), (21, 14), (21, 20), (3, 20)], False),
            ("oval", [(6, 6), (8, 8)], True), ("oval", [(6, 16), (8, 18)], True)],
    "inbox": [("poly", [(3, 13), (6, 4.5), (18, 4.5), (21, 13), (21, 20), (3, 20)], False),
              ("line", [(3, 13), (8, 13), (9, 16), (15, 16), (16, 13), (21, 13)], False)],
    "tune": [("line", [(3, 7), (21, 7)], False), ("line", [(3, 17), (21, 17)], False),
             ("oval", [(13, 4), (17, 10)], True), ("oval", [(7, 14), (11, 20)], True)],
    "sticky_note_2": [("poly", [(4, 4), (20, 4), (20, 15), (15, 20), (4, 20)], False),
                      ("line", [(15, 20), (15, 15), (20, 15)], False),
                      ("line", [(8, 9), (16, 9)], False)],
    "schedule": [("oval", [(3, 3), (21, 21)], False),
                 ("line", [(12, 7), (12, 12), (16, 14)], False)],
}

# What a name nobody drew falls back to: a plain circle, never an error.
_FALLBACK = [("oval", [(5, 5), (19, 19)], False)]


def names():
    return sorted(_ICONS)


def shapes(name):
    """The drawing steps for `name` (a plain ring for an unknown name)."""
    return _ICONS.get(name, _FALLBACK)
