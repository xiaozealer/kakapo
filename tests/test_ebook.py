"""Reading ebooks (kakapo.ebook): small books of every format are built here; no real book is stored in the repo."""
import base64
import os
import tempfile
import unittest
import zipfile

from kakapo import ebook
from kakapo.ebook import BookError, read_book

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
XHTML = """<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>{title}</title></head><body{attrs}>{body}</body></html>"""


def make_epub(path, files, opf_extra="", nav=None, ncx=None, spine=None, encryption=None, cover=True, guide=""):
    """files: {name: (body html, body attributes)} in spine order (or `spine`)."""
    spine = spine or list(files)
    manifest = "".join(f'<item id="d{k}" href="{n}" media-type="application/xhtml+xml"/>' for k, n in enumerate(files))
    if nav:
        manifest += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    if ncx:
        manifest += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    if cover:
        manifest += '<item id="img" href="images/front.png" media-type="image/png" properties="cover-image"/>'
    toc_attr = ' toc="ncx"' if ncx else ""
    itemrefs = "".join(f'<itemref idref="d{list(files).index(n)}"/>' for n in spine)
    opf = (f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f'<dc:title>测试之书</dc:title><dc:creator>某作者</dc:creator><dc:language>zh</dc:language>{opf_extra}</metadata>'
           f'<manifest>{manifest}</manifest><spine{toc_attr}>{itemrefs}</spine>{guide}</package>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", opf)
        for n, (body, attrs) in files.items():
            z.writestr("OEBPS/" + n, XHTML.format(title=n, attrs=attrs, body=body))
        if nav:
            z.writestr("OEBPS/nav.xhtml", XHTML.format(title="nav", attrs="", body=f'<nav epub:type="toc"><ol>{nav}</ol></nav>'))
        if ncx:
            z.writestr("OEBPS/toc.ncx", f'<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><navMap>{ncx}</navMap></ncx>')
        if cover:
            z.writestr("OEBPS/images/front.png", PNG)
        if encryption:
            z.writestr("META-INF/encryption.xml", encryption)
    return path


class EbookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def path(self, name):
        return os.path.join(self.d, name)

    def test_epub3_chapters_follow_the_toc_across_files_in_reading_order(self):
        files = {
            "cover.xhtml": ('<img src="images/front.png"/>', ' epub:type="cover"'),
            "copy.xhtml": ("<p>版权所有，侵权必究。</p>", ' epub:type="frontmatter copyright-page"'),
            "a.xhtml": ('<h1 id="c1">第一章 出发</h1><p>天亮了，<ruby>我<rt>wǒ</rt></ruby>们出发。<a epub:type="noteref" href="#n1">1</a></p>'
                        '<aside epub:type="footnote" id="n1"><p>这是注释。</p></aside><h1 id="c2">第二章 山路</h1><p>山路很长[3]。</p>', ""),
            "b.xhtml": ("<p>还是第二章的内容。</p>", ""),
            "c.xhtml": ('<section epub:type="chapter"><h1>第三章 到达</h1><p>终于到了。</p></section>', ""),
        }
        # the contents list names chapter 3 before chapter 2: chapters must still come out in reading order
        nav = ('<li><a href="copy.xhtml">版权信息</a></li><li><a href="a.xhtml#c1">第一章 出发</a></li><li><a href="c.xhtml">第三章 到达</a></li>'
               '<li><a href="a.xhtml#c2">第二章 山路</a></li>')
        b = read_book(make_epub(self.path("b.epub"), files, nav=nav))
        self.assertEqual((b["title"], b["author"], b["format"], b["lang"]), ("测试之书", "某作者", "EPUB", "zh"))
        self.assertEqual(b["cover"], (PNG, ".png"))
        self.assertEqual([(c["title"], c["kind"]) for c in b["chapters"]],
                         [("版权信息", "front"), ("第一章 出发", "body"), ("第二章 山路", "body"), ("第三章 到达", "body")])
        self.assertEqual(b["chapters"][1]["text"], "天亮了，我们出发。")  # ruby reading, note reference and footnote gone
        self.assertEqual(b["chapters"][2]["text"], "山路很长。\n还是第二章的内容。")  # runs on into the next file; [3] removed

    def test_notes_without_semantic_markup_are_removed_but_ordinary_links_stay(self):
        files = {  # as Kindle/Word conversions write them: no epub:type, notes in another file, reached only through the link
            "a.xhtml": ('<h1 id="c1">第一章</h1><p>他来了<sup><a id="r1" href="notes.xhtml#n1">1</a></sup>，带着<a href="#r1">一封信</a>。'
                        '<sup>①</sup>天黑了<a class="footnote" href="#fn2">[2]</a>。</p><div class="footnotes"><p>2 页脚注。</p></div>', ""),
            "notes.xhtml": ('<h1 id="c2">注释</h1><p id="n1"><a href="a.xhtml#r1">1</a> 这是一条尾注。</p><p id="other">不是注释的一段。</p>', ""),
        }
        nav = '<li><a href="a.xhtml#c1">第一章</a></li><li><a href="notes.xhtml#c2">注释</a></li>'
        b = read_book(make_epub(self.path("n.epub"), files, nav=nav, cover=False))
        self.assertEqual(b["chapters"][0]["text"], "他来了，带着一封信。天黑了。")  # one paragraph: the reference's id does not split it
        self.assertEqual((b["chapters"][1]["title"], b["chapters"][1]["text"], b["chapters"][1]["kind"]), ("注释", "不是注释的一段。", "front"))

    def test_navigation_bars_of_web_books_are_not_read(self):
        nav = '<table><tr><td>←</td><td><a href="p.xhtml">頭髮的故事</a></td><td><b>風波</b><br/>作者：魯迅</td><td><a href="n.xhtml">故鄉</a></td><td>→</td></tr></table>'
        with open(self.path("w.html"), "w", encoding="utf-8") as f:
            f.write(f"<html><body>{nav}<p>正文第一段。</p><p>上一章 | 目录 | 下一章</p><p>他说：“下一章再说吧。”</p></body></html>")
        self.assertEqual(read_book(self.path("w.html"))["chapters"][0]["text"], "正文第一段。\n他说：“下一章再说吧。”")  # story text that names 下一章 stays

    def test_web_exports_lose_what_is_not_reading_text(self):
        page = ('<p>車夫說，『沒有。』<span class="variant-tooltip">一條提示。</span></p><ul><li class="noprint">版本 · 姊妹計劃</li></ul>'
                '<div class="licenseContainer"><p>這部作品在1931年以前出版。</p></div><p style="display:none">隱藏的字。</p><p>完。</p>')
        with open(self.path("w.html"), "w", encoding="utf-8") as f:
            f.write(f"<html><body>{page}</body></html>")
        text = read_book(self.path("w.html"))["chapters"][0]["text"]
        self.assertEqual(text, "車夫說，『沒有。』\n完。")
        self.assertEqual(ebook.quotes(text), "車夫說，「沒有。」\n完。")  # 『』 alone are this edition's quotation marks
        self.assertEqual(ebook.quotes("「他說『好』。」"), "「他說『好』。」")  # inside 「」 they are quotes within a quote

    def test_lines_repeating_the_chapter_title_are_not_read(self):
        files = {"a.xhtml": ("<p>The Selfish Giant.</p><h2>The Selfish Giant.</h2><p>THE SELFISH GIANT</p><p>Every afternoon the children played.</p>", "")}
        b = read_book(make_epub(self.path("t.epub"), files, nav='<li><a href="a.xhtml">The Selfish Giant</a></li>', cover=False))
        self.assertEqual(b["chapters"][0]["text"], "Every afternoon the children played.")

    def test_a_cover_is_found_when_the_book_does_not_mark_an_image(self):
        def png(w, h):  # a PNG header is all the size check reads
            return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"\x08\x06\x00\x00\x00"

        # a web export: the cover entry names the title page, whose only picture is a logo; the cover art is in the first
        # chapter, labelled as such (a wide one and a portrait one)
        files = {"title.xhtml": ('<h2>书名</h2><img alt="logo" src="images/logo"/>', ""),
                 "c1.xhtml": ('<h1>第一章</h1><p>正文。</p><img alt="Cover illustration (a)" src="images/a"/>'
                              '<img alt="Cover illustration (b)" src="images/b"/><img alt="Plate 1" src="images/c"/>', "")}
        path = make_epub(self.path("web.epub"), files, opf_extra='<meta name="cover" content="d0"/>', cover=False)
        with zipfile.ZipFile(path, "a") as z:
            for name, (w, h) in {"logo": (160, 168), "a": (250, 163), "b": (250, 282), "c": (250, 400)}.items():
                z.writestr("OEBPS/images/" + name, png(w, h))
        cover = ebook.read_book(path, "web.epub")["cover"]
        self.assertEqual((ebook.image_size(cover[0]), cover[1]), ((250, 282), ".png"))  # the portrait one labelled a cover, not the plate
        # a cover page with a picture of its own is used as it is
        path = make_epub(self.path("page.epub"), {"cover.xhtml": ('<img src="images/art.png"/>', ""), "c1.xhtml": ("<h1>一</h1><p>正文。</p>", "")},
                         opf_extra='<meta name="cover" content="d0"/>', cover=False)
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("OEBPS/images/art.png", png(600, 900))
        self.assertEqual(ebook.image_size(ebook.read_book(path, "page.epub")["cover"][0]), (600, 900))

    def test_epub2_ncx_guide_volume_titles_and_a_short_real_chapter(self):
        files = {"t.xhtml": ("<h1>测试之书</h1>", ""), "v.xhtml": ("<h1>第一卷</h1>", ""), "c1.xhtml": ("<p>短。</p>", ""),
                 "c2.xhtml": ("<p>第二章的正文。</p>", "")}
        pt = lambda label, src: f"<navPoint><navLabel><text>{label}</text></navLabel><content src=\"{src}\"/></navPoint>"
        ncx = pt("书名页", "t.xhtml") + pt("第一卷", "v.xhtml") + pt("第一章", "c1.xhtml") + pt("第二章", "c2.xhtml")
        guide = '<guide><reference type="title-page" href="t.xhtml"/></guide>'
        b = read_book(make_epub(self.path("b.epub"), files, ncx=ncx, guide=guide, cover=False))
        self.assertIsNone(b["cover"])
        self.assertEqual([(c["title"], c["kind"]) for c in b["chapters"]], [("书名页", "front"), ("第一卷 · 第一章", "body"), ("第二章", "body")])
        self.assertEqual(b["chapters"][1]["text"], "短。")  # a short chapter is kept: nothing is dropped by length

    def test_epub_without_a_toc_has_one_chapter_per_document(self):
        files = {"x.xhtml": ("<h2>楔子</h2><p>很久以前。</p>", ""), "y.xhtml": ("<p>没有标题的一节。</p>", "")}
        b = read_book(make_epub(self.path("b.epub"), files, cover=False))
        self.assertEqual([(c["title"], c["text"]) for c in b["chapters"]], [("楔子", "很久以前。"), ("y.xhtml", "没有标题的一节。")])

    def test_epub_with_drm_is_refused_but_obfuscated_fonts_are_fine(self):
        enc = lambda alg, uri: ('<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
                                f'<enc:EncryptedData><enc:EncryptionMethod Algorithm="{alg}"/><enc:CipherData><enc:CipherReference URI="{uri}"/>'
                                '</enc:CipherData></enc:EncryptedData></encryption>')
        files = {"a.xhtml": ("<p>正文。</p>", "")}
        with self.assertRaisesRegex(BookError, "DRM"):
            read_book(make_epub(self.path("d.epub"), files, encryption=enc("http://www.w3.org/2001/04/xmlenc#aes128-cbc", "OEBPS/a.xhtml")))
        ok = read_book(make_epub(self.path("f.epub"), files, encryption=enc("http://www.idpf.org/2008/embedding", "OEBPS/font.otf")))
        self.assertEqual(ok["chapters"][0]["text"], "正文。")

    def test_gbk_txt_with_a_contents_list_volumes_and_an_opening(self):
        text = ("书名：测试\n作者：张三\n\n目录\n第一章 开始\n第二章 继续\n\n"
                "第一卷 风起\n第一章 开始\n　　他走进了房间。\n　　“你好。”\n第二章 继续\n　　天黑了。\n尾声\n　　完。\n")
        with open(self.path("书.txt"), "wb") as f:
            f.write(text.encode("gb18030"))
        b = read_book(self.path("书.txt"))
        self.assertEqual((b["title"], b["author"], b["format"]), ("书", "张三", "TXT"))
        self.assertEqual([(c["title"], c["kind"]) for c in b["chapters"]],
                         [("开篇", "front"), ("第一卷 风起 · 第一章 开始", "body"), ("第二章 继续", "body"), ("尾声", "body")])
        self.assertEqual(b["chapters"][1]["text"], "他走进了房间。\n“你好。”")

    def test_txt_without_headings_is_cut_into_parts_at_paragraph_breaks(self):
        para = "这是一段很长的文字。" * 60  # 600 characters
        with open(self.path("long.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join([para] * 20))
        b = read_book(self.path("long.txt"))
        self.assertEqual([c["title"] for c in b["chapters"]], ["第1部分", "第2部分"])  # 5400 + 5400 + 1200: a short last part joins the one before
        self.assertEqual(sum(len(c["text"].split("\n")) for c in b["chapters"]), 20)  # no paragraph cut or lost

    def test_german_txt_is_cut_at_its_headings(self):
        titles = ["Vorwort", "Prolog", "Teil II", "Erstes Kapitel", "Kapitel 3", "Kapitel 4: Die Stadt",
                  "Kapitel 5 Der Morgen", "Kapitel 6 - Die Nacht", "Zweiter Teil", "Kapitel XII.", "Epilog – Danach"]
        with open(self.path("de.txt"), "w", encoding="utf-8") as f:
            f.write("".join(f"{t}\nEr ging nach Hause.\n" for t in titles))
        self.assertEqual([c["title"] for c in read_book(self.path("de.txt"))["chapters"]], titles)

    def test_german_heading_forms_found_in_public_domain_books(self):
        for line in ("Siebentes Kapitel", "Einunddreißigstes Kapitel.", "Elfter Teil", "ZWÖLFTES KAPITEL", "VORWORT",
                     "Erster Teil. Die transzendentale Ästhetik"):
            self.assertIsNotNone(ebook.HEADING.match(line), line)

    def test_a_german_volume_heading_prefixes_the_next_chapter(self):
        for volume in ("Teil II", "Zweiter Teil"):
            chapters = ebook.chapters_from_paragraphs([volume, "Erstes Kapitel", "Er ging."], False)
            self.assertEqual([c["title"] for c in chapters], [f"{volume} · Erstes Kapitel"])

    def test_german_headings_with_the_number_first(self):
        for line in ("1. Kapitel", "1. KAPITEL", "12. Kapitel.", "2. Teil", "2. TEIL", "1. Kapitel: Der Anfang", "1. Kapitel Der Anfang",
                     "2. Teil – Die Stadt", "3.Kapitel"):
            self.assertIsNotNone(ebook.HEADING.match(line), line)

    def test_german_headings_with_a_number_word_after(self):
        for line in ("Kapitel Eins", "KAPITEL ZWÖLF", "Teil Zwei", "Kapitel Dreizehn", "Kapitel Einundzwanzig", "Kapitel Dreißig",
                     "Kapitel Drei: Die Stadt", "Kapitel Sieben Der Morgen"):
            self.assertIsNotNone(ebook.HEADING.match(line), line)

    def test_german_introduction_and_afterword_are_headings(self):
        for line in ("Einleitung", "NACHWORT", "Einleitung.", "Nachwort: Zehn Jahre später"):
            self.assertIsNotNone(ebook.HEADING.match(line), line)

    def test_german_txt_with_the_number_first_splits_into_chapters(self):
        paras = ["Einleitung", "Er kam.", "2. Teil", "1. Kapitel", "Er ging.", "2. KAPITEL", "Er blieb.", "Nachwort", "Ende."]
        self.assertEqual([c["title"] for c in ebook.chapters_from_paragraphs(paras, False)],
                         ["Einleitung", "2. Teil · 1. Kapitel", "2. KAPITEL", "Nachwort"])
        for volume in ("1. Teil", "Teil Zwei"):
            chapters = ebook.chapters_from_paragraphs([volume, "Kapitel Eins", "Er ging."], False)
            self.assertEqual([c["title"] for c in chapters], [f"{volume} · Kapitel Eins"])

    def test_german_prose_is_no_heading(self):
        for line in ("Teil der Gruppe blieb zurück.", "Teil 2 des Plans war einfach.", "Kapitel für Kapitel las er weiter.",
                     "Kapitel 3 handelt von Rosen.", "Erstes Kapitel meines Lebens.", "Prolog ist eine Sprache.",
                     "Vorwort und Nachwort fehlten.",
                     "Teil 2 Millionen Euro fehlen.", "Kapitel 3 Absatz 2 regelt das.", "Prolog-Programme sind alt.",
                     "Teil 3 Prozent", "Teil 2 Millionen Euro", "Kapitel 4 Euro pro Stück",
                     "1. Teil des Plans war einfach.", "3. Kapitel und Verse kannte er auswendig.", "2. Teil Millionen Euro",
                     "1. Kapitel lesen", "1. Teilnahme bestätigen", "1. Äpfel kaufen", "2. Der Mann ging.",
                     "Kapitel eins handelt von Rosen.", "Teil acht Stunden später", "Teil Zwei des Plans war einfach.",
                     "Kapitel Einsamkeit", "Teil Vier Millionen Euro", "Einleitung und Schluss fehlten.", "Einleitung des Herausgebers fehlt.",
                     "Nachwort-Entwürfe sind alt."):
            self.assertIsNone(ebook.HEADING.match(line), line)

    def test_html_markdown_docx_and_fb2(self):
        with open(self.path("b.html"), "w", encoding="utf-8") as f:
            f.write("<html><head><title>网页书</title></head><body><h1>第一章</h1><p>一。</p><h1>第二章</h1><p>二。</p><script>x()</script></body></html>")
        self.assertEqual([(c["title"], c["text"]) for c in read_book(self.path("b.html"))["chapters"]], [("第一章", "一。"), ("第二章", "二。")])
        with open(self.path("b.md"), "w", encoding="utf-8") as f:
            f.write("# Chapter 1\n\nIt begins.\n\n# Chapter 2\n\nIt ends.\n")
        self.assertEqual([c["title"] for c in read_book(self.path("b.md"))["chapters"]], ["Chapter 1", "Chapter 2"])

        W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        def p(t, style=""):
            ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
            return f"<w:p>{ppr}<w:r><w:t>{t}</w:t></w:r></w:p>"
        with zipfile.ZipFile(self.path("b.docx"), "w") as z:
            z.writestr("word/document.xml", f"<w:document {W}><w:body>{p('第一章', 'Heading1')}{p('甲。')}{p('第二章', 'Heading1')}{p('乙。')}</w:body></w:document>")
            z.writestr("word/styles.xml", f'<w:styles {W}><w:style w:styleId="Heading1"><w:name w:val="heading 1"/></w:style></w:styles>')
            z.writestr("docProps/core.xml", '<cp:coreProperties xmlns:cp="x" xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>文档书</dc:title></cp:coreProperties>')
        b = read_book(self.path("b.docx"))
        self.assertEqual((b["title"], [(c["title"], c["text"]) for c in b["chapters"]]), ("文档书", [("第一章", "甲。"), ("第二章", "乙。")]))

        fb2 = ('<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" xmlns:l="http://www.w3.org/1999/xlink"><description><title-info>'
               '<author><first-name>三</first-name><last-name>张</last-name></author><book-title>FB书</book-title><coverpage><image l:href="#c.png"/></coverpage>'
               '</title-info></description><body><section><title><p>第一章</p></title><p>一。</p></section><section><title><p>第二章</p></title><p>二。</p></section></body>'
               f'<body name="notes"><section><p>注释</p></section></body><binary id="c.png" content-type="image/png">{base64.b64encode(PNG).decode()}</binary></FictionBook>')
        with zipfile.ZipFile(self.path("b.fb2.zip"), "w") as z:
            z.writestr("b.fb2", fb2)
        b = read_book(self.path("b.fb2.zip"))
        self.assertEqual((b["title"], b["author"], b["format"], b["cover"]), ("FB书", "张 三", "FB2", (PNG, ".png")))
        self.assertEqual([c["text"] for c in b["chapters"]], ["一。", "二。"])

    def test_pdf_paragraphs_drop_page_numbers_and_running_heads_and_join_lines(self):
        page = lambda n, body: f"测试之书\n{body}\n{n}\n"
        pages = [page(1, "第一章 出发\n天亮了，我们收拾好行\n李，出发了。\n路上很安静。"), page(2, "他说：“走\n吧。”"), page(3, "第二章 山路\n山很高。"),
                 page(4, "风很大。")]
        self.assertEqual(ebook.pdf_paragraphs(pages), ["第一章 出发", "天亮了，我们收拾好行李，出发了。", "路上很安静。", "他说：“走吧。”",
                                                       "第二章 山路", "山很高。", "风很大。"])

    def test_kindle_drm_and_unknown_formats_are_explained(self):
        rec0 = 80
        head = bytearray(rec0 + 16)
        head[60:68] = b"BOOKMOBI"
        head[78:82] = rec0.to_bytes(4, "big")
        head[rec0 + 12:rec0 + 14] = (2).to_bytes(2, "big")  # encryption type 2: Kindle DRM
        with open(self.path("b.azw3"), "wb") as f:
            f.write(bytes(head))
        with self.assertRaisesRegex(BookError, "DRM"):
            read_book(self.path("b.azw3"))
        with open(self.path("fake.pdf"), "w") as f:
            f.write("<html><title>502 Proxy Error</title></html>")
        with self.assertRaisesRegex(BookError, "not a PDF"):
            read_book(self.path("fake.pdf"))
        with open(self.path("x.xyz"), "w") as f:
            f.write("x")
        with self.assertRaisesRegex(BookError, "EPUB"):
            read_book(self.path("x.xyz"))
        with open(self.path("empty.txt"), "w") as f:
            f.write("\n\n")
        with self.assertRaisesRegex(BookError, "no text"):
            read_book(self.path("empty.txt"))

    def test_encodings(self):
        for enc in ("utf-8-sig", "utf-16", "big5", "gb18030"):
            self.assertEqual(ebook.decode("第一章 開始。說話".encode(enc)), "第一章 開始。說話", enc)


if __name__ == "__main__":
    unittest.main()
