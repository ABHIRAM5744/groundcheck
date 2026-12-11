"""Build small test documents in memory, using the standard library only."""
import io
import zipfile
import zlib

POLICY = ["Gift cards cannot be returned.",
          "Return shipping is free for orders over $50.",
          "Refunds are issued within 5 business days."]


def docx_bytes(paragraphs=POLICY) -> bytes:
    body = "".join(f'<w:p><w:r><w:t xml:space="preserve">{p}</w:t></w:r></w:p>' for p in paragraphs)
    xml = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
           f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def _pdf(objects: list) -> bytes:
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _stream(data: bytes, compress: bool) -> bytes:
    if compress:
        data = zlib.compress(data)
        return f"<< /Length {len(data)} /Filter /FlateDecode >>\nstream\n".encode() + data + b"\nendstream"
    return f"<< /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"


def pdf_simple(lines=POLICY, compress=True) -> bytes:
    """A PDF with a standard font and literal strings (like many generators)."""
    ops = b"BT /F1 12 Tf 50 750 Td " + b" 0 -16 Td ".join(
        b"(" + l.replace("(", "\\(").replace(")", "\\)").encode() + b") Tj" for l in lines) + b" ET"
    return _pdf([b"<< /Type /Catalog /Pages 2 0 R >>",
                 b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                 b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
                 _stream(ops, compress),
                 b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"])


def pdf_cid(lines=POLICY) -> bytes:
    """A PDF whose text is glyph IDs decoded through a ToUnicode CMap (like Word / LibreOffice)."""
    chars = sorted({c for l in lines for c in l})
    gid = {c: i + 1 for i, c in enumerate(chars)}
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
            f"{len(chars)} beginbfchar\n" + "".join(f"<{gid[c]:04X}> <{ord(c):04X}>\n" for c in chars) +
            "endbfchar\nendcmap CMapName currentdict /CMap defineresource pop end end").encode()
    ops = b"BT /F7 11 Tf 40 760 Td " + b" 0 -15 Td ".join(
        b"<" + "".join(f"{gid[c]:04X}" for c in l).encode() + b"> Tj" for l in lines) + b" ET"
    return _pdf([b"<< /Type /Catalog /Pages 2 0 R >>",
                 b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                 b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F7 5 0 R >> >> /Contents 4 0 R >>",
                 _stream(ops, True),
                 b"<< /Type /Font /Subtype /Type0 /BaseFont /ABCDEF+Calibri /Encoding /Identity-H /ToUnicode 6 0 R >>",
                 _stream(cmap, True)])


def _zipped(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def xlsx_bytes(rows=(("Topic", "Rule"), ("Returns", "Gift cards cannot be returned"),
                     ("Shipping", "Return shipping is free for orders over $50"),
                     ("Refunds", "Refunds are issued within 5 business days"))) -> bytes:
    strings = sorted({c for r in rows for c in r})
    idx = {c: i for i, c in enumerate(strings)}
    sst = "<sst>" + "".join(f"<si><t>{c}</t></si>" for c in strings) + "</sst>"
    sheet = "<worksheet><sheetData>" + "".join(
        f'<row r="{n}">' + "".join(f'<c t="s"><v>{idx[c]}</v></c>' for c in r) + "</row>"
        for n, r in enumerate(rows, 1)) + "</sheetData></worksheet>"
    return _zipped({"xl/sharedStrings.xml": sst, "xl/worksheets/sheet1.xml": sheet})


def pptx_bytes(lines=POLICY) -> bytes:
    body = "".join(f"<a:p><a:r><a:t>{l}</a:t></a:r></a:p>" for l in lines)
    return _zipped({"ppt/slides/slide1.xml": f'<p:sld xmlns:a="a" xmlns:p="p"><p:txBody>{body}</p:txBody></p:sld>'})


def odt_bytes(lines=POLICY) -> bytes:
    body = "".join(f"<text:p>{l}</text:p>" for l in lines)
    return _zipped({"content.xml": f'<office:document-content xmlns:text="t"><office:body>{body}</office:body></office:document-content>'})


def rtf_bytes(lines=POLICY) -> bytes:
    return ("{\\rtf1\\ansi{\\fonttbl{\\f0 Calibri;}}{\\colortbl;\\red0\\green0\\blue0;}\\f0 "
            + "\\par ".join(lines) + "}").encode()
