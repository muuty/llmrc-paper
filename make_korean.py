"""Build both Korean reading copies from main.pdf with BabelDOC 0.5.22."""
import hashlib
import html
import json
import logging
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf
from babeldoc.format.pdf import high_level
from babeldoc.format.pdf.translation_config import TranslationConfig, WatermarkOutputMode
from babeldoc.translator.translator import BaseTranslator, OpenAITranslator, set_translate_rate_limiter

SOURCE = Path("main.pdf")
MEMORY = Path("korean.json")
MONO = Path("main-ko.pdf")
DUAL = Path("main-kor.pdf")
STAMP = Path("main-kor.pdf.source.sha256")
TOKEN = re.compile(r"{v\d+}")


class Korean(BaseTranslator):
    name = model = "local-korean"
    get_formular_placeholder = OpenAITranslator.get_formular_placeholder

    def __init__(self):
        super().__init__("en", "ko", ignore_cache=True)
        self.translations = json.loads(MEMORY.read_text(encoding="utf-8"))
        self.missing = set()
        self.inserts = []

    def do_llm_translate(self, *args):
        raise NotImplementedError

    def do_translate(self, text, *args):
        if text not in self.translations and re.search("[A-Za-z]", TOKEN.sub("", text)):
            self.missing.add(text)
        result = self.translations.get(text)
        if result is not None and (
            not result.strip() or sorted(TOKEN.findall(result)) != sorted(TOKEN.findall(text))
        ):
            self.missing.add(text)
        return result or text


class Layout(high_level.ILTranslator):
    def post_translate_paragraph(self, paragraph, tracker, source, text):
        # Keep original positions in numeric cells, equations and references.
        if source.unicode == text:
            tracker.set_output(text)
            return False
        if "\n" in text or text in ("ACL 익명 제출 원고", "초록"):
            tracker.set_output(text)
            for i, item in enumerate(source.placeholders, 1):
                formula = "".join(c.char_unicode for c in item.formula.pdf_character)
                text = text.replace("{v%d}" % i, formula.strip())
            self.blocks[id(paragraph)] = text
            return True
        # Short labels on tight rows need room for the taller Korean glyphs.
        if source.unicode in ("Goal", "Mention", "None", "Open", "Revisions", "Intentions", "Final", "route"):
            paragraph.box.y2 += 4 if source.unicode == "route" else 2.8
        if paragraph.pdf_style and paragraph.pdf_style.font_size <= 9.1 and len(text) < 35:
            paragraph.pdf_style.font_size *= 0.92
        return super().post_translate_paragraph(paragraph, tracker, source, text)

    def translate(self, doc):
        self.blocks = {}
        super().translate(doc)
        tr = self.translate_engine
        # BabelDOC can skip a paragraph on a translator error without failing the build.
        log = self.translation_config.get_working_file_path("translate_tracking.json")
        for page in json.loads(Path(log).read_text())["page"]:
            for item in page["paragraph"]:
                source = item["input"]
                if item["output"] != (tr.translations.get(source) or source):
                    tr.missing.add(source)
        if tr.missing:
            print(json.dumps(dict.fromkeys(sorted(tr.missing), ""), ensure_ascii=False, indent=2))
            raise ValueError("Update these korean.json entries and preserve all {vN} placeholders.")
        for i, page in enumerate(doc.page):
            for paragraph in page.pdf_paragraph[:]:
                if id(paragraph) in self.blocks:
                    b = paragraph.box
                    tr.inserts.append((i, (b.x, b.y, b.x2, b.y2), self.blocks[id(paragraph)]))
                    page.pdf_paragraph.remove(paragraph)


def typeset_blocks(pdf, inserts):
    # BabelDOC reflows hard breaks. Keep the two-line title and dialogue turns.
    fonts = pymupdf.Archive(str(Path.home() / ".cache/babeldoc/fonts"))
    for i, coords, text in inserts:
        page = pdf[i]
        rect = pymupdf.Rect(coords) * page.transformation_matrix
        if i == 0:
            size = 14 if "\n" in text else 11
            style, align = "Bold", "center"
            rect.y1 = rect.y0 + size * 2.55
        else:
            size, style, align = 9, "Regular", "left"
            rect += (1, 1, -1, -1)
        css = f"""@font-face {{font-family:ko;src:url(SourceHanSerifKR-{style}.ttf)}}
                  body {{font-family:ko; margin:0; font-size:{size}pt; text-align:{align}; line-height:1.19}}"""
        page.insert_htmlbox(rect, html.escape(text).replace("\n", "<br>"), css=css, archive=fonts)
    pdf.subset_fonts()


def build():
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    inputs = max(p.stat().st_mtime_ns for p in (MEMORY, Path(__file__)))
    if (STAMP.exists() and STAMP.read_text().strip() == digest
            and all(p.exists() and p.stat().st_mtime_ns >= inputs for p in (MONO, DUAL))):
        return
    logging.getLogger(high_level.__name__).setLevel(logging.ERROR)
    set_translate_rate_limiter(5000)
    high_level.ILTranslator = Layout
    tr = Korean()
    with TemporaryDirectory(dir=".") as tmp:
        out = Path(tmp).resolve()
        config = TranslationConfig(
            translator=tr, input_file=SOURCE.resolve(), lang_in="en", lang_out="ko",
            doc_layout_model=None, output_dir=out, working_dir=out / "work",
            auto_extract_glossary=False, disable_rich_text_translate=True,
            pool_max_workers=2, qps=5000, min_text_length=1, no_dual=True,
            skip_scanned_detection=True, watermark_output_mode=WatermarkOutputMode.NoWatermark,
        )
        result = high_level.translate(config)
        with pymupdf.open(SOURCE) as en, pymupdf.open(result.mono_pdf_path) as ko, pymupdf.open() as dual:
            typeset_blocks(ko, tr.inserts)
            if len(en) != len(ko) or not re.search("[가-힣]", ko[0].get_text()):
                raise ValueError("Check the translated pages.")
            for i, page in enumerate(en):
                w, h = page.rect.width, page.rect.height
                spread = dual.new_page(width=2 * w, height=h)
                spread.show_pdf_page(pymupdf.Rect(0, 0, w, h), en, i)
                spread.show_pdf_page(pymupdf.Rect(w, 0, 2 * w, h), ko, i)
            ko.save(out / MONO, garbage=4, deflate=True)
            dual.save(out / DUAL, garbage=4, deflate=True)
        if digest != hashlib.sha256(SOURCE.read_bytes()).hexdigest():
            raise ValueError("The English PDF changed during translation.")
        for path in (MONO, DUAL):
            (out / path).replace(path)
        STAMP.write_text(digest + "\n")


if __name__ == "__main__":
    build()
