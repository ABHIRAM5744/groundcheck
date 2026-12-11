"""Read reference documents from files.

  Documents:     .pdf .docx .odt .rtf .txt .md .html  (+ legacy .doc, best effort)
  Spreadsheets:  .xlsx .csv          Slides: .pptx          Data: .json

Standard library only. For PDFs, `pypdf` is used when it is installed (better on
complex layouts); otherwise a built-in extractor reads text from ordinary
text-based PDFs (uncompressed or Flate-compressed content streams). Scanned
PDFs (images) have no text to extract and are reported as such.
"""
from __future__ import annotations

import base64
import csv
import html
import io
import json
import re
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

MAX_UNZIPPED = 120 * 1024 * 1024     # total bytes we will decompress from one Office file
MAX_RATIO = 250                       # compression ratio above this is treated as a zip bomb
MAX_PDF_INFLATED = 200 * 1024 * 1024  # total bytes we will inflate from one PDF


def safe_name(name: str) -> str:
    """A display-safe file name: no folders, control characters or overlong names."""
    name = re.split(r"[\\/]", str(name))[-1]
    name = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "", name).strip(" .") or "file"
    if len(name) > 150:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:140] + dot + ext[:9]) if dot else name[:150]
    return name


SUPPORTED = (".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".md", ".markdown", ".html", ".htm",
             ".xlsx", ".csv", ".pptx", ".json")
IMAGES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic")
MAX_BYTES = 20 * 1024 * 1024


class LoadError(ValueError):
    pass


@dataclass
class Document:
    name: str
    text: str
    kind: str
    pages: int | None = None
    warning: str | None = None

    @property
    def words(self) -> int:
        return len(self.text.split())


# ---------------------------------------------------------------- formats

def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            if enc == "utf-16" and not data[:2] in (b"\xff\xfe", b"\xfe\xff"):
                continue
            return text
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _markdown(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)                 # images
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)              # links -> text
    text = re.sub(r"^\s{0,3}(#{1,6}|[-*+]|\d+[.)]|>)\s+", "", text, flags=re.M)
    text = re.sub(r"[*_`~]{1,3}", "", text)
    return text


_BLOCK_TAGS = r"p|div|li|ul|ol|h[1-6]|br|tr|td|th|table|section|article|header|footer|blockquote|pre"


def _html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style|noscript|template)\b.*?</\1>", " ", text)
    text = re.sub(r"(?is)<!--.*?-->", " ", text)
    text = re.sub(rf"(?i)</?(?:{_BLOCK_TAGS})\b[^>]*>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return html.unescape(text)


def _docx(data: bytes) -> str:
    z = _zip(data, ".docx")
    try:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    except KeyError as exc:
        raise LoadError("not a valid .docx file") from exc
    xml = re.sub(r"<w:tab/>", "\t", xml)
    xml = re.sub(r"<w:br/>|<w:cr/>", "\n", xml)
    paragraphs = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S):
        runs = re.findall(r"<w:t(?: [^>]*)?>(.*?)</w:t>", p, flags=re.S)
        line = html.unescape("".join(runs)).strip()
        if line:
            paragraphs.append(line)
    return "\n".join(paragraphs)


def _rows(rows: list) -> str:
    """Table rows -> sentences. With a text header row, each row reads 'Header: value. Header: value.'"""
    rows = [[str(c).strip() for c in r] for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        return ""
    if len(rows) > 1 and all(h and not re.fullmatch(r"[\d.,\s$%-]*", h) for h in rows[0]):
        header, body = rows[0], rows[1:]
        return "\n".join(". ".join(f"{h}: {v}" for h, v in zip(header, r) if v).rstrip(".") + "." for r in body)
    return "\n".join(" ".join(c for c in r if c) for r in rows)


def _csv(text: str) -> str:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return _rows(list(csv.reader(io.StringIO(text), dialect)))


class _SafeZip:
    """zipfile wrapper that refuses archives that would inflate to absurd sizes (zip bombs)."""

    def __init__(self, data: bytes, what: str):
        try:
            self.z = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, ValueError) as exc:
            raise LoadError(f"not a valid {what} file") from exc
        infos = self.z.infolist()
        total = sum(i.file_size for i in infos)
        if len(infos) > 20_000 or total > MAX_UNZIPPED:
            raise LoadError(f"this {what} file expands to more than {MAX_UNZIPPED // 1024 // 1024} MB; refusing it")
        for i in infos:
            if i.compress_size and i.file_size / i.compress_size > MAX_RATIO and i.file_size > 1_000_000:
                raise LoadError(f"this {what} file looks like a zip bomb; refusing it")

    def namelist(self):
        return self.z.namelist()

    def read(self, name: str) -> bytes:
        with self.z.open(name) as f:
            data = f.read(MAX_UNZIPPED + 1)
        if len(data) > MAX_UNZIPPED:
            raise LoadError("file is too large once unpacked")
        return data


def _zip(data: bytes, what: str) -> _SafeZip:
    return _SafeZip(data, what)


def _xml_text(xml: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def _xlsx(data: bytes) -> str:
    z = _zip(data, ".xlsx")
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in re.findall(r"<si>(.*?)</si>", z.read("xl/sharedStrings.xml").decode("utf-8"), re.S):
            shared.append(_xml_text("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, re.S))))
    sheets = sorted((n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
                    key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[1]).group(1)))
    out = []
    for name in sheets:
        rows = []
        for row in re.findall(r"<row[^>]*>(.*?)</row>", z.read(name).decode("utf-8"), re.S):
            cells = []
            for attrs, body in re.findall(r"<c([^>]*)>(.*?)</c>", row, re.S):
                v = re.search(r"<v>(.*?)</v>", body, re.S)
                t = re.search(r'\bt="(\w+)"', attrs)
                if t and t.group(1) == "s" and v:
                    cells.append(shared[int(v.group(1))] if int(v.group(1)) < len(shared) else "")
                elif t and t.group(1) == "inlineStr":
                    cells.append(_xml_text(body))
                else:
                    cells.append(html.unescape(v.group(1)) if v else "")
            rows.append(cells)
        out.append(_rows(rows))
    return "\n".join(o for o in out if o)


def _pptx(data: bytes) -> str:
    z = _zip(data, ".pptx")
    slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.search(r"slide(\d+)", n).group(1)))
    out = []
    for name in slides:
        xml = z.read(name).decode("utf-8")
        for para in re.findall(r"<a:p>(.*?)</a:p>", xml, re.S):
            line = _xml_text("".join(re.findall(r"<a:t>(.*?)</a:t>", para, re.S))).strip()
            if line:
                out.append(line if re.search(r"[.!?:]$", line) else line + ".")
    return "\n".join(out)


def _odt(data: bytes) -> str:
    z = _zip(data, ".odt")
    try:
        xml = z.read("content.xml").decode("utf-8")
    except KeyError as exc:
        raise LoadError("not a valid .odt file") from exc
    xml = re.sub(r"<text:(?:tab|s)\b[^>]*/>", " ", xml)
    return "\n".join(_xml_text(p).strip() for p in re.findall(r"<text:[ph]\b[^>]*>(.*?)</text:[ph]>", xml, re.S))


_RTF_SKIP = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer", "headerl", "headerr",
             "footerl", "footerr", "listtable", "listoverridetable", "rsidtbl", "latentstyles", "themedata",
             "colorschememapping", "datastore", "generator", "xmlnstbl", "mmathPr", "pgdsctbl", "object",
             "fldinst", "filetbl", "revtbl", "listtext", "pntext", "pntxta", "pntxtb", "author", "operator",
             "title", "company", "nonshppict", "bkmkstart", "bkmkend", "field"}
_RTF_TOKEN = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\([^a-zA-Z])|([{}])|([^\\{}\r\n]+)|[\r\n]+")


def _rtf(text: str) -> str:
    """Minimal RTF reader: walks groups, skips non-body destinations, keeps the text."""
    if not text.lstrip().startswith("{\\rtf"):
        raise LoadError("not a valid .rtf file")
    out, stack, skip, uc, pending_skip = [], [], False, 1, 0
    for m in _RTF_TOKEN.finditer(text):
        word, arg, hexch, sym, brace, plain = m.groups()
        if brace == "{":
            stack.append((skip, uc))
        elif brace == "}":
            skip, uc = stack.pop() if stack else (False, 1)
        elif sym == "*":
            skip = True                                   # {\* ...} unknown destination
        elif word:
            if word in _RTF_SKIP:
                skip = True
            elif skip:
                continue
            elif word in ("par", "line", "row", "page", "sect"):
                out.append("\n")
            elif word in ("tab", "cell"):
                out.append(" ")
            elif word == "uc":
                uc = int(arg or 1)
            elif word == "u":
                out.append(chr(int(arg) % 65536)); pending_skip = uc
            elif word in ("emdash", "endash"):
                out.append("-")
            elif word in ("lquote", "rquote"):
                out.append("'")
            elif word in ("ldblquote", "rdblquote"):
                out.append('"')
        elif skip:
            continue
        elif hexch:
            if pending_skip:
                pending_skip -= 1
            else:
                out.append(bytes.fromhex(hexch).decode("cp1252", "replace"))
        elif sym in ("\\", "{", "}"):
            out.append(sym)
        elif sym == "~":
            out.append(" ")
        elif plain:
            if pending_skip:
                plain, pending_skip = plain[pending_skip:], 0
            out.append(plain)
    return "".join(out)


def _doc(data: bytes) -> str:
    """Legacy Word 97-2003: pull readable text runs out of the binary (best effort)."""
    if not data.startswith(b"\xd0\xcf\x11\xe0"):
        raise LoadError("not a valid .doc file")
    runs = re.findall(rb"(?:[\x20-\x7e\r\t]\x00){20,}", data)
    text = "\n".join(r.decode("utf-16-le") for r in runs)
    if len(text.split()) < 8:
        runs = re.findall(rb"[\x20-\x7e\r\t\x91-\x97]{40,}", data)
        text = "\n".join(r.decode("cp1252") for r in runs if len(set(r)) > 12)
    noise = re.compile(r"^(?:Default Paragraph Font|Normal|Table Normal|No List|Heading \d|Title|Body Text|"
                       r"Times New Roman|Calibri|Arial|Symbol|Cambria|Root Entry|WordDocument|SummaryInformation)$")
    return "\n".join(l for l in text.replace("\r", "\n").split("\n") if not noise.match(l.strip()))


def _json(text: str) -> str:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LoadError(f"invalid JSON: {exc}") from exc
    out = []

    def walk(o):
        if isinstance(o, str):
            out.append(o)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)
    return "\n".join(s for s in out if len(s.split()) > 2)


# ---------------------------------------------------------------- PDF

_PDF_STR = rb"\((?:\\.|[^\\()]|\((?:\\.|[^\\()])*\))*\)"


def _pdf_literal(s: bytes) -> bytes:
    """Raw bytes of a PDF literal string body (between the parentheses)."""
    out, i = bytearray(), 0
    esc = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f",
           b"(": b"(", b")": b")", b"\\": b"\\"}
    while i < len(s):
        c = s[i:i + 1]
        if c == b"\\" and i + 1 < len(s):
            n = s[i + 1:i + 2]
            if n in esc:
                out += esc[n]; i += 2; continue
            m = re.match(rb"[0-7]{1,3}", s[i + 1:i + 4])
            if m:
                out.append(int(m.group(), 8) & 0xFF); i += 1 + len(m.group()); continue
            i += 2 if n in (b"\n", b"\r") else 1
            continue
        out += c; i += 1
    return bytes(out)


def _hexbytes(h: bytes) -> bytes:
    h = re.sub(rb"[^0-9A-Fa-f]", b"", h)
    return bytes.fromhex((h + b"0" * (len(h) % 2)).decode())


class _CMap:
    """A font's ToUnicode map: glyph codes -> text."""

    def __init__(self, data: bytes):
        self.map, self.width = {}, 1

        def uni(h: bytes) -> str:
            return _hexbytes(h).decode("utf-16-be", "replace")

        for block in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
            for src, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", block):
                self.width = max(self.width, len(src) // 2)
                self.map[int(src, 16)] = uni(dst)
        for block in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
            for lo, hi, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]*>|\[[^\]]*\])", block):
                self.width = max(self.width, len(lo) // 2)
                a, b = int(lo, 16), int(hi, 16)
                if dst.startswith(b"["):
                    for k, d in enumerate(re.findall(rb"<([0-9A-Fa-f]*)>", dst)):
                        self.map[a + k] = uni(d)
                else:
                    base = _hexbytes(dst[1:-1])
                    for k in range(min(b - a, 65535) + 1):
                        v = int.from_bytes(base, "big") + k
                        self.map[a + k] = v.to_bytes(len(base), "big").decode("utf-16-be", "replace")

    def decode(self, raw: bytes) -> str:
        w = self.width
        return "".join(self.map.get(int.from_bytes(raw[i:i + w], "big"), "")
                       for i in range(0, len(raw) - w + 1, w))


def _pdf_show(raw: bytes, cmap) -> str:
    return cmap.decode(raw) if cmap else raw.decode("latin-1")


def _pdf_text_ops(content: bytes, fonts: dict) -> str:
    lines, current, cmap = [], [], None
    token = re.compile(
        rb"/([^\s/\[\]()<>]+)\s+-?[\d.]+\s+Tf"                               # 1 font
        rb"|(" + _PDF_STR + rb")\s*(Tj|'|\")"                                # 2,3 string
        rb"|<([0-9A-Fa-f\s]*)>\s*Tj"                                          # 4 hex string
        rb"|\[((?:" + _PDF_STR + rb"|<[0-9A-Fa-f\s]*>|[^\]])*)\]\s*TJ"      # 5 array
        rb"|(-?[\d.]+)\s+(-?[\d.]+)\s+T[dD]\b"                               # 6,7 move
        rb"|\b(T\*|ET)\b", re.S)                                              # 8 new line
    for m in token.finditer(content):
        if m.group(1):
            cmap = fonts.get(m.group(1))
        elif m.group(2):
            if m.group(3) in (b"'", b'"') and current:
                lines.append("".join(current)); current = []
            current.append(_pdf_show(_pdf_literal(m.group(2)[1:-1]), cmap))
        elif m.group(4) is not None:
            current.append(_pdf_show(_hexbytes(m.group(4)), cmap))
        elif m.group(5) is not None:
            for p in re.finditer(rb"(" + _PDF_STR + rb")|<([0-9A-Fa-f\s]*)>|(-?\d+(?:\.\d+)?)", m.group(5), re.S):
                if p.group(1):
                    current.append(_pdf_show(_pdf_literal(p.group(1)[1:-1]), cmap))
                elif p.group(2) is not None:
                    current.append(_pdf_show(_hexbytes(p.group(2)), cmap))
                elif float(p.group(3)) < -180:                  # big kerning gap = a space
                    current.append(" ")
        elif m.group(6) is not None:
            if float(m.group(7)) != 0 and current:               # vertical move = new line
                lines.append("".join(current)); current = []
            elif float(m.group(6)) > 0 and current and not current[-1].endswith(" "):
                current.append(" ")
        elif m.group(8):
            if current:
                lines.append("".join(current)); current = []
    if current:
        lines.append("".join(current))
    return "\n".join(l.strip() for l in lines if l.strip())


def _pdf_filters(header: bytes) -> list:
    m = re.search(rb"/Filter\s*(\[[^\]]*\]|/\w+)", header)
    return re.findall(rb"/(\w+)", m.group(1)) if m else []


class _Budget:
    """How many more bytes this PDF may inflate to (PDF bomb protection)."""

    def __init__(self, n: int | None = None):
        self.left = MAX_PDF_INFLATED if n is None else n

    def take(self, n: int) -> None:
        self.left -= n
        if self.left < 0:
            raise LoadError("this PDF expands to far more data than a document should; refusing it")


def _inflate(body: bytes, budget) -> bytes:
    d = zlib.decompressobj()
    cap = min(budget.left, 64 * 1024 * 1024) + 1 if budget else 64 * 1024 * 1024 + 1
    out = d.decompress(body, cap)
    if budget:
        budget.take(len(out))
    if d.unconsumed_tail:
        raise LoadError("a PDF stream expands too much; refusing it")
    return out


def _pdf_decode(body: bytes, filters: list, budget=None):
    """Apply the stream's filters in order; None if one is unsupported."""
    for f in filters:
        if f in (b"FlateDecode", b"Fl"):
            try:
                body = _inflate(body, budget)
            except zlib.error:
                return None
        elif f in (b"ASCII85Decode", b"A85"):
            raw = body.strip()
            raw = raw[2:] if raw.startswith(b"<~") else raw
            raw = raw[:-2] if raw.endswith(b"~>") else raw
            try:
                body = base64.a85decode(re.sub(rb"\s", b"", raw))
            except ValueError:
                return None
        elif f in (b"ASCIIHexDecode", b"AHx"):
            body = _hexbytes(body.split(b">")[0])
        else:
            return None                                 # DCT, JBIG2, LZW...: not text
    return body


def _pdf_objects(data: bytes) -> dict:
    """{object number: (dictionary bytes, decoded stream or None)} incl. object streams."""
    objs, budget = {}, _Budget()
    for m in re.finditer(rb"(\d+)\s+\d+\s+obj\b(.*?)\bendobj", data, re.S):
        body = m.group(2)
        sm = re.search(rb"stream\r?\n", body)
        if sm:
            head = body[:sm.start()]
            raw = re.sub(rb"\r?\n?endstream\s*$", b"", body[sm.end():].rstrip())
            objs[int(m.group(1))] = (head, _pdf_decode(raw, _pdf_filters(head), budget))
        else:
            objs[int(m.group(1))] = (body, None)
        if len(objs) > 500_000:
            raise LoadError("this PDF has too many objects; refusing it")
    for head, stream in list(objs.values()):          # compressed object streams (PDF 1.5+)
        if stream and re.search(rb"/Type\s*/ObjStm", head):
            first = int(re.search(rb"/First\s+(\d+)", head).group(1))
            nums = [int(x) for x in stream[:first].split()]
            offs = [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
            for k, (num, off) in enumerate(offs):
                end = offs[k + 1][1] if k + 1 < len(offs) else len(stream) - first
                objs.setdefault(num, (stream[first + off:first + end], None))
    return objs


def _pdf_builtin(data: bytes) -> tuple:
    objs = _pdf_objects(data)

    def deref(v: bytes) -> bytes:
        r = re.fullmatch(rb"\s*(\d+)\s+\d+\s+R\s*", v)
        return objs.get(int(r.group(1)), (b"", None))[0] if r else v

    # font resource name -> ToUnicode map (names are assumed consistent across pages)
    fonts = {}
    for head, _ in objs.values():
        fm = re.search(rb"/Font\s*(<<(?:[^<>]|<<[^<>]*>>)*>>|\d+\s+\d+\s+R)", head)
        if not fm:
            continue
        for name, num in re.findall(rb"/([^\s/<>\[\]()]+)\s+(\d+)\s+\d+\s+R", deref(fm.group(1))):
            font = objs.get(int(num), (b"", None))[0]
            tu = re.search(rb"/ToUnicode\s+(\d+)\s+\d+\s+R", font)
            if tu and objs.get(int(tu.group(1)), (b"", None))[1]:
                fonts.setdefault(name, _CMap(objs[int(tu.group(1))][1]))

    texts = []
    for head, stream in objs.values():
        if stream and b"BT" in stream and not re.search(rb"/Subtype\s*/(Image|XML)|/Type\s*/(XRef|ObjStm|Metadata)|/ToUnicode|/CMapName", head + stream[:200]):
            t = _pdf_text_ops(stream, fonts)
            if t:
                texts.append(t)
    pages = len(re.findall(rb"/Type\s*/Page(?!s)", data)) or None
    return "\n".join(texts), pages


def _pdf(data: bytes) -> tuple:
    if not data.startswith(b"%PDF"):
        raise LoadError("not a PDF file")
    try:
        from pypdf import PdfReader                     # optional, better results
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages), len(reader.pages)
    except ImportError:
        return _pdf_builtin(data)
    except Exception:                                   # damaged file: try the simple reader
        return _pdf_builtin(data)


# ---------------------------------------------------------------- entry points

def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)          # join hyphenated line breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    # re-join sentences that were wrapped across lines (common in PDFs)
    text = re.sub(r"(?<![.!?:;\n])\n(?=[a-z0-9(])", " ", text)
    return text.strip()


def load_bytes(name: str, data: bytes) -> Document:
    name = safe_name(name)
    if len(data) > MAX_BYTES:
        raise LoadError(f"{name}: file is larger than {MAX_BYTES // 1024 // 1024} MB")
    if not data:
        raise LoadError(f"{name}: the file is empty")
    ext = Path(name).suffix.lower()
    pages, warning = None, None
    if ext in IMAGES:
        raise LoadError(f"{name}: this is an image, so there is no text to read. "
                        "Export the document as a PDF with selectable text, or paste the text instead.")
    if ext == ".pdf":
        text, pages = _pdf(data)
    elif ext == ".docx":
        text = _docx(data)
    elif ext == ".doc":
        text = _doc(data)
        warning = "Old Word format: text was recovered on a best-effort basis. Save as .docx for exact results."
    elif ext == ".xlsx":
        text = _xlsx(data)
    elif ext == ".pptx":
        text = _pptx(data)
    elif ext == ".odt":
        text = _odt(data)
    elif ext == ".rtf":
        text = _rtf(_decode(data))
    elif ext in (".html", ".htm"):
        text = _html(_decode(data))
    elif ext in (".md", ".markdown"):
        text = _markdown(_decode(data))
    elif ext == ".csv":
        text = _csv(_decode(data))
    elif ext == ".json":
        text = _json(_decode(data))
    elif ext in (".txt", ".text", ".log", ""):
        text = _decode(data)
    else:
        sample = data[:4000]
        if b"\x00" in sample or sum(32 <= b < 127 or b in (9, 10, 13) for b in sample) < 0.9 * len(sample):
            raise LoadError(f"{name}: '{ext}' files can't be read. "
                            f"Use one of: {', '.join(SUPPORTED)}")
        text = _decode(data)                       # unknown extension but plain text
    text = _tidy(text)
    if not text:
        hint = (" It looks like a scanned PDF (pictures of pages); run it through OCR or paste the text."
                if ext == ".pdf" else "")
        raise LoadError(f"{name}: no readable text found.{hint}")
    return Document(name, text, ext.lstrip(".") or "txt", pages, warning)


def load_path(path) -> Document:
    p = Path(path)
    return load_bytes(p.name, p.read_bytes())
