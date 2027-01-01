"""Read an ebook into its title, author, cover and chapters of plain text (the studio's Books, `kakapo speak --chapter`).

read_book(path) -> {title, author, lang, format, cover: (bytes, ext) | None, traditional,
                    division, notes_removed,
                    chapters: [{title, text, kind}]}       kind: body | front | back | notes (only body is read by default)
division: how the chapters were found, "contents" (the book's own table), "headings", "documents" (one per file of the
book) or "parts" (cut by length: nothing in the book says where a chapter starts). notes: "keep" leaves footnotes in the
text, where the book has them; by default they are left out and counted (notes_removed).

Formats, and what reads them:
- EPUB 2/3: zipfile + the standard library's XML and HTML parsers. Chapters come from the book's own table of contents
  (EPUB3 nav, then the NCX), each running from its entry to the next in reading (spine) order, across files; text before
  the first entry becomes an opening chapter. Without a table of contents: one chapter per spine document. Cover, title
  page, copyright, contents, dedication, index and note documents are marked by their epub:type / guide entry / title and
  left out by default (never by length). Footnote references and notes are removed through their epub:type.
- TXT and Markdown: the encoding is found (BOM, UTF-8, charset_normalizer when installed, GB18030, Big5, UTF-16);
  chapters start at heading lines (第…章/回/节/卷, 序章, 楔子, 尾声, Chapter 12, # Title).
- HTML: h1/h2 headings when there are several, else the heading lines as in TXT.
- DOCX: Heading 1 (else Heading 2) paragraphs, else heading lines. FB2 (also zipped): its sections and cover.
- RTF, DOC, ODT: macOS textutil to text first. PDF: pdftotext (poppler); page numbers and repeated headers and
  footers removed, lines joined into paragraphs, the first page as the cover (pdftoppm). Scanned PDFs (no text) are refused.
- MOBI, AZW, AZW3: the `mobi` package unpacks them to EPUB/HTML; without it, Calibre's ebook-convert when installed
  (neither is required; the error says what to do).
Books with DRM cannot be read in any format; that is detected and said (EPUB encryption.xml, MOBI header).
"""
import html
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from posixpath import dirname, join, normpath
from urllib.parse import unquote

from kakapo.languages import PACKS

FORMATS = {".epub": "EPUB", ".txt": "TXT", ".text": "TXT", ".md": "Markdown", ".markdown": "Markdown", ".html": "HTML", ".htm": "HTML",
           ".xhtml": "HTML", ".docx": "DOCX", ".fb2": "FB2", ".rtf": "RTF", ".doc": "DOC", ".odt": "ODT", ".pdf": "PDF",
           ".mobi": "MOBI", ".azw": "AZW", ".azw3": "AZW3", ".prc": "MOBI", ".kfx": "KFX"}
ACCEPT = ",".join(sorted(FORMATS)) + ",.zip"  # for the file chooser (.fb2.zip)
PART_CHARS = 5000  # a book without any chapter heading is cut into parts of about this many characters, at paragraph breaks

HAN = re.compile(r"[\u3400-\u9fff]")
# a line that starts a chapter: short, and nothing but a heading
HEADING = re.compile(r"^(?:第[0-9０-９零〇一二两三四五六七八九十百千万]+[章回节節卷集部篇幕话話](?:[\s\u3000:：、.·．\-—_]*\S.{0,30})?"
                     r"|(?:序章|序言|序|前言|引言|楔子|引子|尾声|尾聲|后记|後記|终章|終章|番外)(?:[\s\u3000:：、.·\-—]*\S.{0,30})?"
                     r"|(?:chapter|part|book|prologue|epilogue)\b[\s.:]*(?:[0-9ivxlc]+|[a-z]+)?\b.{0,40}"
                     + "".join(f"|{pack.CHAPTER_HEADING}" for pack in PACKS.values())  # the book's language is not known yet
                     + r"|#{1,3}\s+\S.{0,40})$", re.IGNORECASE)
VOLUME = re.compile(r"^(?:第[0-9０-９零〇一二两三四五六七八九十百千万]+[卷部集篇]|卷[0-9零〇一二两三四五六七八九十百千]+|(?:part|book)\b"
                    + "".join(f"|{pack.VOLUME_HEADING}" for pack in PACKS.values()) + ")", re.IGNORECASE)
# a navigation bar of a web-derived book: "← previous | title | next →", or nothing but 上一章 / 目录 / 下一章 links
NAVBAR = re.compile(r"^(?:[←‹«].{0,80}|.{0,80}[→›»]|(?:[\W_]*(?:上一[章页頁篇节節]|下一[章页頁篇节節]|目录|目錄|返回目录|返回目錄|返回书页|返回書頁|书签|書籤|"
                    r"previous|next|contents|prev)[\W_]*){2,})$", re.IGNORECASE)
NOT_READ = {  # epub:type / guide types of documents that are not read aloud by default -> kind
    "cover": "front", "titlepage": "front", "title-page": "front", "halftitlepage": "front", "copyright-page": "front", "copyright": "front",
    "toc": "front", "dedication": "front", "imprint": "front", "colophon": "back", "index": "back", "loi": "front", "lot": "front",
    "footnotes": "notes", "endnotes": "notes", "rearnotes": "notes", "notes": "notes", "landmarks": "front", "bibliography": "back",
}
NOT_READ_TITLE = re.compile(r"^\s*(?:版权(?:信息|页|声明)?|版權(?:信息|頁)?|目录|目錄|封面|扉页|扉頁|书名页|献词|獻詞|出版说明|图书在版编目.*|内容简介|作者简介|注释|注解|尾注|脚注|附注|参考文献|"
                            r"关于|關於|关于本书|關於本書|致谢|致謝|鸣谢|鳴謝|版本说明|"
                            r"copyright|contents|table of contents|cover|title page|dedication|about the author|about this (?:digital )?edition|about|credits|"
                            r"acknowledge?ments|also by .*|index|notes)\s*$", re.IGNORECASE)
NOTE_TYPES = {"footnote", "endnote", "rearnote", "note", "footnotes", "endnotes", "rearnotes", "noteref"}
BLOCK = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "blockquote", "section", "article", "dt", "dd", "pre", "figcaption",
         "aside", "header", "footer", "table", "ul", "ol", "dl", "body", "center", "hr"}
SKIP = {"script", "style", "head", "rt", "rp", "svg", "math", "nav", "template"}
VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "wbr", "source", "image"}
NS = {"opf": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/", "ncx": "http://www.daisy.org/z3986/2005/ncx/",
      "c": "urn:oasis:names:tc:opendocument:xmlns:container", "enc": "http://www.w3.org/2001/04/xmlenc#"}
FONT_OBFUSCATION = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}


class BookError(ValueError):
    """The book cannot be read; the message says why, for the user."""


# ---------------------------------------------------------------- text helpers
def tidy(text):
    """One paragraph: whitespace collapsed, no spaces between Chinese characters, note markers like [12] removed."""
    text = text.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip(" \u3000")
    if len(text) <= 45 and HEADING.match(text):  # a heading keeps its space: 第一章 出发
        return text
    text = re.sub(r"(?<=[\u3400-\u9fff，。！？；：、“”‘’（）《》…—]) (?=[\u3400-\u9fff，。！？；：、“”‘’（）《》…—])", "", text)
    return re.sub(r"\[\d{1,3}\]|［\d{1,3}］|\[注\d*\]|〔\d{1,3}〕", "", text).strip()


def same_title(line, title):
    """A line that only repeats the chapter's title ("The Selfish Giant." under the title The Selfish Giant)."""
    key = lambda t: re.sub(r"[\W_]+", "", t).lower()
    return bool(key(title)) and key(line) == key(title)


def chinese(text):
    sample = text[:20000]
    return len(HAN.findall(sample)) > 0.2 * max(len(re.sub(r"\s", "", sample)), 1)


def decode(data):
    """Bytes of a text file -> str, whatever the encoding (Chinese books are often GBK or Big5)."""
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(bom):
            return data[len(bom):].decode(enc, errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if data[:2000].count(b"\x00") > 200:  # UTF-16 without a byte-order mark
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                t = data.decode(enc)
                if chinese(t) or t.isascii():
                    return t
            except UnicodeDecodeError:
                pass
    # GB18030 accepts almost any byte sequence, Big5 text included, so both are tried and the one whose result has fewer
    # characters no real text would have (private use, rare extension A, replacement characters) wins
    found = []
    for enc in ("gb18030", "big5"):
        try:
            t = data.decode(enc)
        except UnicodeDecodeError:
            continue
        odd = sum(1 for c in t if "\ue000" <= c <= "\uf8ff" or "\u3400" <= c <= "\u4dbf" or c == "\ufffd")
        found.append((odd / max(len(t), 1), enc, t))
    if found and min(found)[0] < 0.01:
        return min(found)[2]
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(data[:200000]).best()
        if best is not None and best.encoding:
            return data.decode(best.encoding, errors="replace")
    except ImportError:
        pass
    return min(found)[2] if found else data.decode("utf-8", errors="replace")


_t2s = None


def traditional(text):
    """True when the text is mostly Traditional Chinese (None when OpenCC is not installed to tell)."""
    conv = _converter()
    if conv is None:
        return None
    han = "".join(HAN.findall(text[:60000]))[:20000]
    if len(han) < 50:
        return False
    return sum(a != b for a, b in zip(han, conv.convert(han))) > 0.03 * len(han)


def quotes(text):
    """Dialogue marked only with 『』 (some Traditional editions use them as the main quotation marks) as 「」, the marks
    the line splitter knows (script.segments); 『』 inside 「」 stay as they are."""
    if "『" in text and "「" not in text and "“" not in text:
        return text.replace("『", "「").replace("』", "」")
    return text


def to_simplified(text):
    conv = _converter()
    return conv.convert(text) if conv else text


def _converter():
    global _t2s
    if _t2s is None:
        try:
            import opencc

            _t2s = opencc.OpenCC("t2s")
        except Exception:
            _t2s = False
    return _t2s or None


# ---------------------------------------------------------------- HTML -> paragraphs, anchors and headings
# Footnotes. The markup lists and the marker heuristic are adapted from ebook2audiobook (lib/core.py: footnote_markup,
# find_noterefs, get_note_block; https://github.com/DrewThomasson/ebook2audiobook, Apache License 2.0), with Chinese
# markers added (①, 〔1〕, 注1). References: what Word, InDesign, LibreOffice, Calibre, Pandoc and others write.
REF_CLASSES = {"footnote", "endnote", "noteref", "footnote-ref", "footnote-reference", "_idfootnotelink", "_idendnotelink",
               "sdfootnoteanc", "sdendnoteanc", "reference"}
BODY_CLASSES = {"footnote", "footnotes", "endnote", "endnotes", "footnote-list", "footnote-back", "footnote-backref", "notes-header",
                "_idfootnotes", "_idfootnote", "_idendnotes", "_idendnote", "references", "reflist", "mw-references-wrap"}
# not part of the reading text: print and export exclusions (MediaWiki, CMSs), edit links; tooltips and licence boxes too
NOT_TEXT_CLASSES = {"noprint", "noexport", "ws-noexport", "mw-editsection", "hidden", "screen-only"}
MARKER = re.compile(r"^[\[(（〔［]?\s*(?:\d{1,4}|[a-z]{1,2}|[ivxlc]{1,6}|[*†‡§¶#]{1,3}|注\s*\d{0,3}|[\u2460-\u2487\u2776-\u277f])\s*[\])）〕］]?\.?$",
                    re.IGNORECASE)
NOTE_HREF = re.compile(r"#[^#]*(?:note|fn|ftn|edn|zhu)", re.IGNORECASE)


class _Html(HTMLParser):
    """Events of one (X)HTML document: ("para", text, heading level or 0, raw start) and ("anchor", id); an anchor comes
    just before the paragraph it is in. Notes and note references, scripts, ruby readings and the like are skipped;
    epub:type values seen on the outer elements are kept in `types`; `noterefs`: [(href, marker)] of the references
    removed, so a note reached only through its link can be removed too (drop_notes). keep_notes: the notes' own text is
    read like any other (their markers are not); `removed` counts those left out."""

    def __init__(self, keep_notes=False):
        super().__init__(convert_charrefs=True)
        self.keep_notes, self.removed = keep_notes, 0
        self.events, self.buf, self.stack, self.skip, self.types, self.title, self.level = [], [], [], 0, set(), "", 0
        self.anchors, self.noterefs, self.flushes, self._in_title = [], [], 0, False

    def flush(self):
        raw = "".join(self.buf).strip()
        t = tidy(raw)
        self.buf = []
        self.flushes += 1
        if t and not NAVBAR.match(t):
            self.events += [("anchor", x) for x in self.anchors]
            self.anchors = []
            self.events.append(("para", t, self.level, raw[:16]))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        et = set((a.get("epub:type") or "").split()) | set((a.get("role") or "").replace("doc-", "").split())
        cls = set((a.get("class") or "").lower().split())
        if tag == "title":
            self._in_title = True
        if tag in ("body", "section", "div", "article") and len(self.stack) <= 4:
            self.types |= et
        anchor = a.get("id") or (a.get("name") if tag == "a" else None)
        if tag in VOID:
            if tag == "br" and not self.skip:
                self.buf.append("\n")
            if tag == "hr" and not self.skip:
                self.flush()
            if anchor and not self.skip:
                self.anchors.append(anchor)
            return
        style, ident = (a.get("style") or "").lower(), (a.get("id") or "").lower()
        ref = tag in ("a", "sup", "span") and (bool(cls & REF_CLASSES) or "noteref" in et or ident.startswith("ftnt_ref") or "mso-footnote-id" in style
                                              or "mso-endnote-id" in style)
        body = tag not in ("a", "sup", "span") and (bool(cls & BODY_CLASSES) or ident.startswith(("sdfootnote", "sdendnote"))
                                                    or "mso-element:footnote" in style or "mso-element:endnote" in style)
        hidden = bool(cls & NOT_TEXT_CLASSES) or any("tooltip" in c or "licen" in c for c in cls) or bool(re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", style))
        note = body or bool(et & NOTE_TYPES - {"noteref"})
        self.removed += note and not ref and not self.keep_notes and not self.skip
        skipping = tag in SKIP or "noteref" in et or ref or hidden or (note and not self.keep_notes)
        if not self.skip and tag in BLOCK:
            self.flush()
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6") and not self.skip:
            self.level = int(tag[1])
        if anchor and not self.skip:
            self.anchors.append(anchor)
        self.stack.append((tag, skipping, len(self.buf), self.flushes, a.get("href") or ""))
        if skipping:
            self.skip += 1
            if ref and a.get("href"):
                self.noterefs.append((a["href"], ""))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if not any(x[0] == tag for x in self.stack):
            return
        while self.stack:
            t, skipping, pos, flushes, href = self.stack.pop()
            if skipping:
                self.skip -= 1
            if t == tag:
                break
        if not skipping and not self.skip and t in ("a", "sup") and flushes == self.flushes:  # a note marker: a link or superscript like [1], ①
            text = "".join(self.buf[pos:]).strip()
            in_sup = t == "sup" or any(x[0] == "sup" for x in self.stack)
            if text and MARKER.match(text) and (t == "sup" or (("#" in href) and (in_sup or text.startswith(("[", "〔", "［")) or NOTE_HREF.search(href)
                                                                                or not text.isascii()))):
                del self.buf[pos:]
                if t == "a":
                    self.noterefs.append((href, text.strip("[]()（）〔〕［］.:, ")))
        if not self.skip and tag in BLOCK:
            self.flush()
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.level = 0

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.buf.append(data)

    def close(self):
        super().close()
        self.flush()
        self.events += [("anchor", x) for x in self.anchors]
        self.anchors = []


def drop_notes(events, targets):
    """Remove notes reached only through a reference link: the paragraph at a target id, when it starts with the
    reference's own marker ("1", "[1]", "①"); anything else at that id is running text and is kept."""
    out, want = [], None
    for e in events:
        if e[0] == "anchor":
            want = targets.get(e[1], want)
            out.append(e)
            continue
        if want is not None:
            if want and re.match(r"^[\[(（〔［]?\s*" + re.escape(want) + r"(?![\w])", e[3]):
                want = None
                continue
            want = None
        out.append(e)
    return out


def parse_html(text, keep_notes=False):
    p = _Html(keep_notes)
    p.feed(text)
    p.close()
    return p


# ---------------------------------------------------------------- chapters from plain paragraphs
def chapters_from_paragraphs(paras, lang_zh=True):
    """Paragraphs -> chapters at heading lines. A heading with no text under it is a volume title (kept as the prefix of
    the next chapter) or a table-of-contents line (dropped). Text before the first heading becomes an opening chapter.
    Without any heading: parts of about PART_CHARS characters."""
    heads = [i for i, p in enumerate(paras) if len(p) <= 45 and HEADING.match(p.strip())]
    if not heads:
        return parts(paras, lang_zh)
    out, prefix = [], ""
    if heads[0] > 0:
        text = "\n".join(paras[:heads[0]])
        out.append({"title": "开篇" if lang_zh else "Opening", "text": text, "kind": "front" if len(text) < 300 else "body"})
    for k, h in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(paras)
        title = re.sub(r"^#+\s*", "", paras[h]).strip()
        body = "\n".join(paras[h + 1:end]).strip()
        if not body:
            if VOLUME.match(title):
                prefix = title
            continue  # a contents line, or a volume title kept for the next chapter
        out.append({"title": f"{prefix} · {title}" if prefix else title, "text": body, "kind": "front" if NOT_READ_TITLE.match(title) else "body"})
        prefix = ""
    return out


def parts(paras, lang_zh=True, size=PART_CHARS):
    out, cur, n = [], [], 0
    for p in paras:
        cur.append(p)
        n += len(p)
        if n >= size:
            out.append(cur)
            cur, n = [], 0
    if cur:
        if out and n < size / 4:
            out[-1] += cur
        else:
            out.append(cur)
    return [{"title": f"第{k + 1}部分" if lang_zh else f"Part {k + 1}", "text": "\n".join(c), "kind": "body", "part": True} for k, c in enumerate(out)]


def paragraphs(text):
    return [t for t in (tidy(x) for x in re.split(r"\n", text)) if t and not NAVBAR.match(t)]


# ---------------------------------------------------------------- formats
def read_txt(data, name):
    text = decode(data)
    paras = paragraphs(text)
    zh = chinese(text)
    author = ""
    for p in paras[:20]:
        m = re.match(r"^(?:作者|作\s*者|author)\s*[:：]\s*(.{1,30})$", p, re.IGNORECASE)
        if m:
            author = m.group(1).strip()
            break
    return {"title": stem(name), "author": author, "chapters": chapters_from_paragraphs(paras, zh), "lang": "zh" if zh else ""}


def read_html_text(text, name, keep_notes=False):
    p = parse_html(text, keep_notes)
    found = len(p.events)
    if not keep_notes:
        p.events = drop_notes(p.events, {unquote(h.partition("#")[2]): m for h, m in p.noterefs if h.startswith("#")})
    removed = p.removed + found - len(p.events)
    paras = [e[1] for e in p.events if e[0] == "para"]
    zh = chinese(" ".join(paras[:200]))
    heads = {}
    for e in p.events:
        if e[0] == "para" and e[2] in (1, 2):
            heads.setdefault(e[2], []).append(e[1])
    level = next((lv for lv in (1, 2) if len(heads.get(lv, [])) >= 2), None)
    if level is None:
        chapters = chapters_from_paragraphs(paras, zh)
    else:
        chapters, cur = [], None
        for e in p.events:
            if e[0] != "para":
                continue
            if e[2] and e[2] <= level:
                cur = {"title": e[1], "text": [], "kind": "front" if NOT_READ_TITLE.match(e[1]) else "body"}
                chapters.append(cur)
            elif cur is None:
                cur = {"title": "开篇" if zh else "Opening", "text": [e[1]], "kind": "body"}
                chapters.append(cur)
            else:
                cur["text"].append(e[1])
        chapters = [{**c, "text": "\n".join(c["text"])} for c in chapters if c["text"]]
    return {"title": tidy(p.title) or stem(name), "author": "", "chapters": chapters, "lang": "zh" if zh else "", "notes_removed": removed}


def image_size(data):
    """(width, height) of a PNG, GIF or JPEG from its header, or None (another format, or unreadable)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    if data[:2] == b"\xff\xd8":
        k = 2
        while k + 9 < len(data):
            if data[k] != 0xFF:
                return None
            marker, length = data[k + 1], int.from_bytes(data[k + 2:k + 4], "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # start of frame: height, then width
                return int.from_bytes(data[k + 7:k + 9], "big"), int.from_bytes(data[k + 5:k + 7], "big")
            k += 2 + length
    return None


def cover_sized(data, least=200):
    """True when a picture is big enough to be a book's cover: its longer side at least `least` pixels (logos and icons
    are smaller); a picture whose size cannot be read counts."""
    size = image_size(data)
    return size is None or max(size) >= least


def image_ext(path, kind="", data=b""):
    """The file extension for a picture: from its name, else its media type, else its own header (web exports drop the
    extension)."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
        return ext
    if kind in ("image/png", "image/gif", "image/webp", "image/jpeg"):
        return {"image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}.get(kind, ".jpg")
    return ".png" if data[:8] == b"\x89PNG\r\n\x1a\n" else ".gif" if data[:4] == b"GIF8" else ".webp" if data[8:12] == b"WEBP" else ".jpg"


def read_epub(path, keep_notes=False):
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile as ex:
        raise BookError("this EPUB file is damaged (not a zip archive)") from ex
    names = set(z.namelist())
    read = lambda n: z.read(n)
    try:
        opf_path = ET.fromstring(read("META-INF/container.xml")).find(".//c:rootfile", NS).get("full-path")
    except (KeyError, AttributeError, ET.ParseError) as ex:
        raise BookError("this EPUB has no readable package file (META-INF/container.xml)") from ex
    base = dirname(opf_path)
    href = lambda h, rel=base: normpath(join(rel, unquote(h.split("#")[0]))) if h else ""
    opf = ET.fromstring(read(opf_path))
    items = {}
    for it in opf.findall(".//opf:manifest/opf:item", NS):
        items[it.get("id")] = {"href": href(it.get("href")), "type": it.get("media-type", ""), "props": set((it.get("properties") or "").split())}
    if "META-INF/encryption.xml" in names:  # DRM: content documents encrypted (font obfuscation is harmless)
        enc = ET.fromstring(read("META-INF/encryption.xml"))
        for ed in enc.findall(".//enc:EncryptedData", NS):
            alg = ed.find("enc:EncryptionMethod", NS)
            ref = ed.find(".//enc:CipherReference", NS)
            if (alg is None or alg.get("Algorithm") not in FONT_OBFUSCATION) and ref is not None and re.search(r"\.x?html?$", ref.get("URI", "")):
                raise BookError("this book is protected by DRM, so its text cannot be read. Use a DRM-free copy.")
    meta = lambda tag: tidy(" ".join((e.text or "") for e in opf.findall(f".//dc:{tag}", NS)[:1]))
    spine = [items[r.get("idref")]["href"] for r in opf.findall(".//opf:spine/opf:itemref", NS)
             if r.get("idref") in items and "html" in items[r.get("idref")]["type"]]
    guide = {}
    for r in opf.findall(".//opf:guide/opf:reference", NS):
        guide[href(r.get("href"))] = (r.get("type") or "").lower()
    # the cover: EPUB3 cover-image, the EPUB2 <meta name="cover">, a guide cover page's first image, an image named cover
    cover = None
    cid = next((i for i, it in items.items() if "cover-image" in it["props"]), None)
    m = opf.find(".//opf:metadata/opf:meta[@name='cover']", NS)
    if cid is None and m is not None and m.get("content") in items:
        cid = m.get("content")
    if cid is None:
        cid = next((i for i, it in items.items() if it["type"].startswith("image/") and "cover" in (i + it["href"]).lower()), None)
    kinds = {it["href"]: it["type"] for it in items.values()}

    def page_images(page, labelled=False):
        """The pictures of a page big enough to be a cover (not logos or icons), in page order; with labelled, only those
        whose tag calls them a cover (their alt, title or file name)."""
        if not page or page not in names:
            return []
        out = []
        for tag in re.finditer(r"<(?:img|image)\b[^>]*>", read(page).decode("utf-8", "replace"), re.IGNORECASE):
            src = re.search(r"""(?:\bsrc|xlink:href)\s*=\s*["']([^"']+)["']""", tag.group(0), re.IGNORECASE)
            path = href(html.unescape(src.group(1)), dirname(page)) if src else ""
            if path not in names or (labelled and "cover" not in tag.group(0).lower()):
                continue
            data = read(path)
            if cover_sized(data):
                out.append((data, image_ext(path, kinds.get(path, ""), data)))
        return out

    def page_image(page):
        return next(iter(page_images(page)), None)

    def portrait(c):  # book covers are taller than wide
        size = image_size(c[0])
        return size[1] / max(size[0], 1) if size else 0.0

    if cid is not None and items[cid]["type"].startswith("image/") and items[cid]["href"] in names:
        cover = (read(items[cid]["href"]), image_ext(items[cid]["href"], items[cid]["type"]))
    elif cid is not None:  # the cover entry names a page (a title page): its picture, if it has one
        cover = page_image(items[cid]["href"])
    if cover is None:
        page = next((h for h, t in guide.items() if t == "cover"), None)
        cover = page_image(page) if page else None
    if cover is None:  # a picture the first pages call a cover (web exports put the cover art in the first chapter);
        named = [c for doc in spine[:3] for c in page_images(doc, labelled=True)]  # of several, the most portrait
        cover = max(named, key=portrait) if named else None
    # every spine document: its paragraphs, anchors, and whether it is read by default
    stream, at, doc_kind, doc_title = [], {}, {}, {}
    parsed = {doc: parse_html(decode(read(doc)), keep_notes) for doc in spine if doc in names}
    removed = 0
    targets = {}  # document -> {fragment: marker} of every note reference in the book (endnotes live in other documents)
    for doc, p in parsed.items():
        for h, marker in p.noterefs:
            path, _, frag = h.partition("#")
            if frag and ":" not in path:
                targets.setdefault(href(path, dirname(doc)) if path else doc, {}).setdefault(unquote(frag), marker)
    for doc in spine:
        if doc not in parsed:
            continue
        p = parsed[doc]
        found = len(p.events)
        if not keep_notes:
            p.events = drop_notes(p.events, targets.get(doc, {}))
        removed += p.removed + found - len(p.events)
        kinds = [NOT_READ[t] for t in p.types | {guide.get(doc, "")} if t in NOT_READ]
        doc_kind[doc] = kinds[0] if kinds else "body"
        at[(doc, None)] = len(stream)
        for e in p.events:
            if e[0] == "anchor":
                at.setdefault((doc, e[1]), len(stream))
            else:
                stream.append((doc, e[1], e[2]))
                doc_title.setdefault(doc, e[1] if e[2] else "")
        doc_title[doc] = doc_title.get(doc) or tidy(p.title)
    toc = _epub_toc(z, opf, items, names, href)
    entries = []
    for title, h, frag in toc:
        pos = at.get((h, frag), at.get((h, None)))
        if pos is not None and title:
            entries.append((pos, title, h))
    entries.sort(key=lambda e: e[0])  # reading order, not the order of the table of contents file
    chapters = []
    zh = chinese(" ".join(s[1] for s in stream[:300]))
    if entries:
        if entries[0][0] > 0:
            chapters.append(_chapter("开篇" if zh else "Opening", stream[:entries[0][0]], doc_kind))
        prefix = ""
        for k, (pos, title, h) in enumerate(entries):
            end = entries[k + 1][0] if k + 1 < len(entries) else len(stream)
            body = stream[pos:end]
            while body and same_title(body[0][1], title):  # the heading (and any running head repeating it) is not read
                body = body[1:]
            if not body:  # an entry with no text of its own before the next (a volume over its first chapter)
                prefix = f"{prefix} · {title}" if prefix and prefix != title else title
                continue
            chapters.append(_chapter(f"{prefix} · {title}" if prefix and prefix != title else title, body, doc_kind))
            prefix = ""
    else:
        for k, doc in enumerate(d for d in spine if (d, None) in at):
            pos = at[(doc, None)]
            end = next((at[(d, None)] for d in spine[spine.index(doc) + 1:] if (d, None) in at), len(stream))
            title = doc_title.get(doc) or (f"第{k + 1}部分" if zh else f"Part {k + 1}")
            body = stream[pos:end]
            while body and same_title(body[0][1], title):
                body = body[1:]
            chapters.append(_chapter(title[:40], body, doc_kind))
    chapters = [c for c in chapters if c["text"]]
    from kakapo.language import tag as language_tag

    return {"title": meta("title") or stem(path), "author": meta("creator"), "lang": language_tag(meta("language")) or ("zh" if zh else ""),
            "chapters": chapters, "cover": cover, "division": "contents" if entries else "documents", "notes_removed": removed}


def _chapter(title, body, doc_kind):
    kinds = [doc_kind.get(s[0], "body") for s in body]
    kind = "body" if "body" in kinds else (kinds[0] if kinds else "body")
    if NOT_READ_TITLE.match(title):
        kind = "front"
    return {"title": tidy(title), "text": "\n".join(s[1] for s in body), "kind": kind}


def _epub_toc(z, opf, items, names, href):
    """[(title, document, fragment)] from the EPUB3 nav document, else the NCX; [] when neither works."""
    nav = next((it["href"] for it in items.values() if "nav" in it["props"]), None)
    if nav in names:
        out = _NavToc(dirname(nav), href)
        out.feed(z.read(nav).decode("utf-8", "replace"))
        if out.entries:
            return out.entries
    spine = opf.find(".//opf:spine", NS)
    ncx_id = spine.get("toc") if spine is not None else None
    ncx = items.get(ncx_id, {}).get("href") or next((it["href"] for it in items.values() if it["type"] == "application/x-dtbncx+xml"), None)
    if ncx in names:
        try:
            root = ET.fromstring(z.read(ncx))
        except ET.ParseError:
            return []
        out = []
        for np_ in root.iter(f"{{{NS['ncx']}}}navPoint"):
            label = np_.find("ncx:navLabel/ncx:text", NS)
            content = np_.find("ncx:content", NS)
            if content is not None and label is not None:
                src = content.get("src", "")
                out.append((tidy(label.text or ""), href(src, dirname(ncx)), unquote(src.split("#")[1]) if "#" in src else None))
        return out
    return []


class _NavToc(HTMLParser):
    """The entries of an EPUB3 nav document's toc (<nav epub:type="toc">), in document order."""

    def __init__(self, base, href):
        super().__init__(convert_charrefs=True)
        self.base, self.href, self.entries, self.in_toc, self.depth, self.cur = base, href, [], False, 0, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "nav":
            self.depth += 1
            if "toc" in (a.get("epub:type") or "").split() or a.get("role") == "doc-toc":
                self.in_toc = self.depth
        elif tag == "a" and self.in_toc and a.get("href"):
            src = a["href"]
            self.cur = [self.href(src, self.base), unquote(src.split("#")[1]) if "#" in src else None, ""]

    def handle_endtag(self, tag):
        if tag == "nav":
            if self.in_toc == self.depth:
                self.in_toc = False
            self.depth -= 1
        elif tag == "a" and self.cur:
            self.entries.append((tidy(self.cur[2]), self.cur[0], self.cur[1]))
            self.cur = None

    def handle_data(self, data):
        if self.cur is not None:
            self.cur[2] += data


def read_docx(path, keep_notes=False):
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        z = zipfile.ZipFile(path)
        doc = ET.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as ex:
        raise BookError("this DOCX file is damaged") from ex
    names = {}
    if "word/styles.xml" in z.namelist():
        for s in ET.fromstring(z.read("word/styles.xml")).iter(W + "style"):
            n = s.find(W + "name")
            names[s.get(W + "styleId")] = (n.get(W + "val") if n is not None else "") or ""
    paras = []  # (text, heading level or 0)
    for p in doc.iter(W + "p"):
        sid = p.find(f"{W}pPr/{W}pStyle")
        style = (names.get(sid.get(W + "val"), sid.get(W + "val")) if sid is not None else "").lower()
        ol = p.find(f"{W}pPr/{W}outlineLvl")
        m = re.match(r"(?:heading|标题|標題)\s*(\d)", style)
        level = int(m.group(1)) if m else (1 if style == "title" else (int(ol.get(W + "val")) + 1 if ol is not None else 0))
        text = "".join(t.text or "" if t.tag == W + "t" else ("\t" if t.tag == W + "tab" else "\n") for t in p.iter() if t.tag in (W + "t", W + "tab", W + "br"))
        text = tidy(text)
        if text:
            paras.append((text, level))
    title = author = ""
    if "docProps/core.xml" in z.namelist():
        core = ET.fromstring(z.read("docProps/core.xml"))
        title = tidy(" ".join(e.text or "" for e in core.iter("{http://purl.org/dc/elements/1.1/}title")))
        author = tidy(" ".join(e.text or "" for e in core.iter("{http://purl.org/dc/elements/1.1/}creator")))
    zh = chinese(" ".join(t for t, _ in paras[:300]))
    level = next((lv for lv in (1, 2) if sum(1 for _, x in paras if x == lv) >= 2), None)
    if level is None:
        chapters = chapters_from_paragraphs([t for t, _ in paras], zh)
    else:
        chapters, cur = [], None
        for t, lv in paras:
            if lv and lv <= level:
                cur = {"title": t, "text": [], "kind": "front" if NOT_READ_TITLE.match(t) else "body"}
                chapters.append(cur)
            elif lv and cur is not None and not cur["text"]:
                cur["title"] += f" · {t}"
            else:
                if cur is None:
                    cur = {"title": "开篇" if zh else "Opening", "text": [], "kind": "body"}
                    chapters.append(cur)
                cur["text"].append(t)
        chapters = [{**c, "text": "\n".join(c["text"])} for c in chapters if c["text"]]
    notes = []  # Word keeps them in files of their own; the ones without an id above 0 are separators
    for part in ("word/footnotes.xml", "word/endnotes.xml"):
        if part in z.namelist():
            notes += [t for e in ET.fromstring(z.read(part)) if (e.get(W + "id") or "").isdigit() and int(e.get(W + "id")) > 0
                      if (t := tidy("".join(x.text or "" for x in e.iter(W + "t"))))]
    if keep_notes:
        chapters += notes_chapter(notes, zh)
    return {"title": title or stem(path), "author": author, "chapters": chapters, "lang": "zh" if zh else "", "notes_removed": 0 if keep_notes else len(notes)}


def read_fb2(data, name, keep_notes=False):
    try:
        root = ET.fromstring(data)
    except ET.ParseError as ex:
        raise BookError("this FB2 file is damaged") from ex
    ns = root.tag[1:].split("}")[0] if root.tag.startswith("{") else ""
    q = lambda t: f"{{{ns}}}{t}" if ns else t
    text_of = lambda e: tidy("".join(e.itertext())) if e is not None else ""
    info = root.find(f"{q('description')}/{q('title-info')}")
    title = text_of(info.find(q("book-title"))) if info is not None else ""
    author = ""
    if info is not None and info.find(q("author")) is not None:
        a = info.find(q("author"))
        author = " ".join(x for x in (text_of(a.find(q(t))) for t in ("last-name", "first-name", "middle-name", "nickname")) if x)
    cover = None
    img = info.find(f"{q('coverpage')}/{q('image')}") if info is not None else None
    if img is not None:
        ref = next((v for k, v in img.attrib.items() if k.endswith("href")), "").lstrip("#")
        for b in root.iter(q("binary")):
            if b.get("id") == ref:
                import base64

                ext = {"image/png": ".png", "image/gif": ".gif"}.get(b.get("content-type", ""), ".jpg")
                cover = (base64.b64decode(b.text or ""), ext)
    bodies = [b for b in root.findall(q("body")) if b.get("name") not in ("notes", "comments")]
    notes = [s for b in root.findall(q("body")) if b.get("name") in ("notes", "comments") for s in b.findall(q("section"))]
    if not bodies:
        raise BookError("this FB2 book has no text")
    tops = [s for b in bodies for s in b.findall(q("section"))]
    if len(tops) == 1 and tops[0].findall(q("section")):
        tops = tops[0].findall(q("section"))

    def paras_of(sec):
        out = []
        for e in sec:
            tag = e.tag.split("}")[-1]
            if tag in ("p", "subtitle", "v", "text-author"):
                if text_of(e):
                    out.append(text_of(e))
            elif tag in ("section", "poem", "stanza", "cite", "epigraph"):
                out += paras_of(e)
        return out

    chapters = []
    for k, s in enumerate(tops):
        t = tidy(" ".join(text_of(p) for p in s.findall(f"{q('title')}/*"))) or f"{k + 1}"
        body = paras_of(s)
        if body:
            chapters.append({"title": t, "text": "\n".join(body), "kind": "front" if NOT_READ_TITLE.match(t) else "body"})
    zh = chinese(" ".join(c["text"][:500] for c in chapters[:5]))
    if keep_notes:
        chapters += notes_chapter([line for s in notes for line in paras_of(s)], zh)
    return {"title": title or stem(name), "author": author, "chapters": chapters, "cover": cover, "lang": "zh" if zh else "",
            "division": "contents", "notes_removed": 0 if keep_notes else len(notes)}


def notes_chapter(paras, zh):
    """The notes a file keeps apart from its text, as a last chapter (not read unless it is chosen); [] without any."""
    return [{"title": "注释" if zh else "Notes", "text": "\n".join(paras), "kind": "notes"}] if paras else []


def read_with_textutil(path):
    if not shutil.which("textutil"):
        raise BookError(f"{os.path.splitext(path)[1]} books are read with macOS textutil, which this computer does not have; save the book as EPUB, DOCX or TXT")
    r = subprocess.run(["textutil", "-convert", "txt", "-stdout", path], capture_output=True)
    if r.returncode:
        raise BookError("this file could not be read: " + r.stderr.decode("utf-8", "replace").strip()[:200])
    return read_txt(r.stdout, path)


def read_pdf(path):
    with open(path, "rb") as f:
        if b"%PDF" not in f.read(1024):
            raise BookError("this file is not a PDF (it may be a web page saved under a .pdf name, or a broken download)")
    if not shutil.which("pdftotext"):
        raise BookError("PDF books need pdftotext (poppler: brew install poppler)")
    r = subprocess.run(["pdftotext", "-enc", "UTF-8", path, "-"], capture_output=True)
    if r.returncode:
        err = r.stderr.decode("utf-8", "replace")
        raise BookError("this PDF is password-protected" if "ncrypt" in err or "assword" in err else "this PDF could not be read: " + err.strip()[:200])
    pages = r.stdout.decode("utf-8", "replace").split("\f")
    if sum(len(p.strip()) for p in pages) < 30 * max(len(pages), 1):
        raise BookError("this PDF has no text layer (a scan): text recognition (OCR) is not supported. Use an EPUB or a PDF with text.")
    paras = pdf_paragraphs(pages)
    info = {}
    if shutil.which("pdfinfo"):
        for line in subprocess.run(["pdfinfo", path], capture_output=True).stdout.decode("utf-8", "replace").splitlines():
            k, _, v = line.partition(":")
            info[k.strip()] = v.strip()
    zh = chinese(" ".join(paras[:300]))
    cover = None
    if shutil.which("pdftoppm"):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["pdftoppm", "-jpeg", "-f", "1", "-l", "1", "-scale-to", "900", "-singlefile", path, os.path.join(d, "c")], capture_output=True)
            if os.path.exists(os.path.join(d, "c.jpg")):
                cover = (open(os.path.join(d, "c.jpg"), "rb").read(), ".jpg")
    return {"title": info.get("Title") or stem(path), "author": info.get("Author", ""), "chapters": chapters_from_paragraphs(paras, zh),
            "cover": cover, "lang": "zh" if zh else ""}


def pdf_paragraphs(pages):
    """pdftotext pages -> paragraphs: page numbers and repeated headers/footers dropped, wrapped lines joined."""
    norm = lambda s: re.sub(r"\d+", "#", s.strip())
    edge = {}
    page_lines = [[x for x in p.splitlines() if x.strip()] for p in pages]
    for lines in page_lines:
        for x in set(norm(x) for x in lines[:2] + lines[-2:]):
            edge[x] = edge.get(x, 0) + 1
    repeated = {k for k, n in edge.items() if len(page_lines) >= 4 and n >= 0.4 * len(page_lines)}
    paras, cur = [], ""
    for lines in page_lines:
        for k, x in enumerate(lines):
            s = x.strip()
            if re.fullmatch(r"[-—–\s]*(?:第\s*)?\d+\s*(?:页|頁)?[-—–\s]*|[ivxlc]+", s, re.IGNORECASE):
                continue
            if (k < 2 or k >= len(lines) - 2) and norm(s) in repeated:
                continue
            new_para = not cur or x.startswith(("  ", "\u3000")) or HEADING.match(s) or HEADING.match(cur)
            if new_para:
                if cur:
                    paras.append(cur)
                cur = s
            elif cur.endswith("-") and s[:1].islower():
                cur = cur[:-1] + s
            else:
                cur += ("" if HAN.match(cur[-1:]) or HAN.match(s[:1]) or cur[-1:] in "，。！？；：、“”" else " ") + s
            if re.search(r"[。！？!?…”」』]$", cur) and len(cur) > 1:
                paras.append(cur)
                cur = ""
    if cur:
        paras.append(cur)
    return [tidy(p) for p in paras if tidy(p)]


def read_kindle(path, keep_notes=False):
    with open(path, "rb") as f:
        head = f.read(4096)
    if head[60:68] not in (b"BOOKMOBI", b"TEXtREAd"):
        raise BookError("this is not a Kindle book that can be read (KFX and Print Replica books are not supported); convert it to EPUB first")
    rec0 = int.from_bytes(head[78:82], "big")
    with open(path, "rb") as f:
        f.seek(rec0)
        r0 = f.read(16)
    if int.from_bytes(r0[12:14], "big") != 0:
        raise BookError("this Kindle book is protected by DRM, so its text cannot be read. Use a DRM-free copy.")
    try:
        import mobi
    except ImportError as ex:
        if calibre():
            return read_with_calibre(path, keep_notes)
        raise BookError("Kindle books (MOBI, AZW, AZW3) need the `mobi` package or Calibre, and neither is installed; or convert the book to EPUB first") from ex
    tmp, out = mobi.extract(path)
    try:
        if out.lower().endswith(".epub"):
            book = read_epub(out, keep_notes)
        else:
            book = read_html_text(decode(open(out, "rb").read()), path, keep_notes)
            covers = [os.path.join(dp, f) for dp, _, fs in os.walk(tmp) for f in fs if "cover" in f.lower() and f.lower().endswith((".jpg", ".jpeg", ".png", ".gif"))]
            if covers:
                book["cover"] = (open(covers[0], "rb").read(), os.path.splitext(covers[0])[1].lower())
        book["title"] = book.get("title") or stem(path)
        return book
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def calibre():
    """Calibre's ebook-convert, when it is installed (on the PATH or in the macOS app)."""
    return shutil.which("ebook-convert") or next((p for p in ("/Applications/calibre.app/Contents/MacOS/ebook-convert",) if os.path.exists(p)), None)


def read_with_calibre(path, keep_notes=False):
    """Convert to EPUB with Calibre, then read the EPUB. The options are those ebook2audiobook uses (lib/core.py
    convert2epub, Apache License 2.0): one flowing document per chapter, chapters at page breaks."""
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "book.epub")
        r = subprocess.run([calibre(), path, out, "--input-encoding=utf-8", "--output-profile=generic_eink", "--flow-size=0", "--chapter-mark=pagebreak",
                            "--page-breaks-before",
                            "//*[name()='h1' or name()='h2' or name()='h3' or name()='h4' or name()='h5']", "--disable-font-rescaling"], capture_output=True)
        if r.returncode or not os.path.exists(out):
            raise BookError("Calibre could not convert this book: " + r.stderr.decode("utf-8", "replace").strip()[-200:])
        return read_epub(out, keep_notes)


def stem(path):
    return re.sub(r"\.(fb2)$", "", os.path.splitext(os.path.basename(path))[0], flags=re.IGNORECASE)


def read_book(path, name=None, notes="drop"):
    """The book at path (name: its original file name, for the format and the fallback title; notes: "drop" or "keep").
    Raises BookError."""
    if notes not in ("drop", "keep"):
        raise ValueError('notes must be "drop" or "keep"')
    keep = notes == "keep"
    name = name or os.path.basename(path)
    low = name.lower()
    ext = os.path.splitext(low)[1]
    if low.endswith(".fb2.zip") or (ext == ".zip" and zipfile.is_zipfile(path)):
        with zipfile.ZipFile(path) as z:
            inner = next((n for n in z.namelist() if n.lower().endswith(tuple(FORMATS))), None)
            if inner is None:
                raise BookError("this zip holds no book")
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, os.path.basename(inner))
                with open(p, "wb") as f:
                    f.write(z.read(inner))
                return read_book(p, os.path.basename(inner), notes)
    fmt = FORMATS.get(ext)
    if fmt is None:
        raise BookError(f"{ext or 'this'} files are not books this studio can read; it reads " + ", ".join(sorted(set(FORMATS.values()) - {"KFX"})))
    if fmt == "KFX":
        raise BookError("KFX Kindle books cannot be read; convert the book to EPUB first")
    data = None
    if fmt in ("TXT", "Markdown", "HTML", "FB2"):
        with open(path, "rb") as f:
            data = f.read()
    if fmt == "EPUB":
        book = read_epub(path, keep)
    elif fmt in ("TXT", "Markdown"):
        book = read_txt(data, name)
    elif fmt == "HTML":
        book = read_html_text(decode(data), name, keep)
    elif fmt == "DOCX":
        book = read_docx(path, keep)
    elif fmt == "FB2":
        book = read_fb2(data, name, keep)
    elif fmt in ("RTF", "DOC", "ODT"):
        book = read_with_textutil(path)
    elif fmt == "PDF":
        book = read_pdf(path)
    else:
        book = read_kindle(path, keep)
    parts_only = [c.pop("part", False) for c in book["chapters"]]
    book["division"] = "parts" if any(parts_only) else book.get("division") or "headings"
    book.setdefault("notes_removed", 0)
    book["title"] = html.unescape(book.get("title") or "") or stem(name)
    book["format"] = fmt
    book.setdefault("cover", None)
    book.setdefault("author", "")
    if not book["chapters"]:
        raise BookError("no text was found in this book")
    sample = " ".join(c["text"][:2000] for c in book["chapters"][:10])
    book["traditional"] = traditional(sample) if chinese(sample) else False
    return book


def main(argv=None):
    """`python -m kakapo.ebook book.epub`: the chapters found, with their lengths (a check of the reader)."""
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="python -m kakapo.ebook", description="Show the chapters this studio finds in a book.")
    ap.add_argument("book")
    ap.add_argument("--text", type=int, default=0, metavar="N", help="also print the text of chapter N")
    args = ap.parse_args(argv)
    try:
        b = read_book(args.book)
    except BookError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    print(f"{b['title']} · {b['author']} · {b['format']} · cover: {'yes' if b['cover'] else 'no'} · traditional: {b['traditional']}")
    for k, c in enumerate(b["chapters"], 1):
        print(f"{k:4d} {'  ' if c['kind'] == 'body' else '- '}{c['title'][:40]:<40} {len(c['text']):7d} chars  {c['kind']}")
    if args.text:
        print(b["chapters"][args.text - 1]["text"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
