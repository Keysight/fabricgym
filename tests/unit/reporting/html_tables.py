"""Parse a report's ``.data-table`` tables, for assertions on cells rather
than on substrings of the page."""

from html.parser import HTMLParser


class DataTables(HTMLParser):
    """Each ``.data-table`` as rows of cells (text, classes, title, style),
    whether it sits inside a collapsed ``details``, plus the text of the
    ``.table-summary`` line and of any ``.placeholder``."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[dict] = []
        self.summary = ""
        self.placeholder = ""
        self._depth_details = 0
        self._cell: dict | None = None
        self._in: str | None = None
        self._open = False  # inside a .data-table

    def handle_starttag(self, tag, attrs):  # type: ignore[no-untyped-def]
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "details":
            self._depth_details += 1
        elif tag == "table" and "data-table" in classes:
            self.tables.append({"collapsed": self._depth_details > 0, "rows": []})
            self._open = True
        elif tag == "tr" and self._open:
            self.tables[-1]["rows"].append([])
        elif tag in ("td", "th") and self._open:
            self._cell = {
                "text": "",
                "classes": classes,
                "title": a.get("title"),
                "style": a.get("style"),
            }
        elif tag == "p" and "table-summary" in classes:
            self._in = "summary"
        elif tag == "p" and "placeholder" in classes:
            self._in = "placeholder"

    def handle_endtag(self, tag):  # type: ignore[no-untyped-def]
        if tag == "details":
            self._depth_details -= 1
        elif tag == "table":
            self._open = False
        elif tag in ("td", "th") and self._cell is not None:
            self.tables[-1]["rows"][-1].append(self._cell)
            self._cell = None
        elif tag == "p":
            self._in = None

    def handle_data(self, data):  # type: ignore[no-untyped-def]
        if self._cell is not None:
            self._cell["text"] += data
        elif self._in == "summary":
            self.summary += data
        elif self._in == "placeholder":
            self.placeholder += data


def column(table: dict, label: str) -> list[str]:
    """One column's body cells by its header label."""
    header, *rows = table["rows"]
    index = [cell["text"] for cell in header].index(label)
    return [row[index]["text"] for row in rows]


def tables_under(html: str, heading: str) -> list[dict]:
    """The data tables of the slot headed ``heading`` (its ``<h4>``)."""
    parsed = DataTables()
    parsed.feed(html.split(f"<h4>{heading}</h4>", 1)[1].split('<div class="plot">', 1)[0])
    return parsed.tables
