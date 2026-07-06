"""
Build double-clickable docs: one HTML + one PDF from the markdown in docs/.

  HTML : docs/TalendFramework_Docs.html  — open in any browser; inline SVG
         diagrams render offline, Mermaid blocks render when online (mermaid CDN).
  PDF  : docs/TalendFramework_Docs.pdf   — text + tables (xhtml2pdf) with the
         two architecture diagrams appended as vector pages (svglib + pypdf).

  python scripts/build_docs.py
"""

import io
import re
from pathlib import Path

import markdown
from pypdf import PdfReader, PdfWriter
from reportlab.graphics import renderPDF
from svglib.svglib import svg2rlg
from xhtml2pdf import pisa

BASE = Path(__file__).resolve().parent.parent
DOCS = BASE / "docs"
DIAGRAMS = DOCS / "diagrams"

SECTIONS = [
    ("Documentation Index", DOCS / "README.md"),
    ("Runbook", DOCS / "RUNBOOK.md"),
    ("Architecture", DOCS / "ARCHITECTURE.md"),
    ("Config Reference", BASE / "GENERIC_FRAMEWORK_README.md"),
]

# CSS class -> (fill, stroke) so svglib (which ignores <style> classes) still
# renders the diagram colours in the PDF.
CLASS_FILL = {
    "gray": ("#e9edf2", "#c2cad6"),
    "blue": ("#dde8fb", "#a3c0ea"),
    "green": ("#daefe0", "#9bd0ab"),
    "amber": ("#fbeed1", "#e5c987"),
    "red": ("#f7dcdc", "#e3a8a8"),
}

CSS = """
body{font:13px/1.5 'Segoe UI',system-ui,sans-serif;color:#1f2430;max-width:60em;margin:1.5em auto;padding:0 1.2em}
h1{font-size:1.7em;border-bottom:2px solid #4a6fa5;padding-bottom:.2em;color:#2c3e57;margin-top:1.4em}
h2{font-size:1.3em;color:#2c3e57;border-bottom:1px solid #dde3ea;padding-bottom:.15em;margin-top:1.6em}
h3{font-size:1.08em;color:#3a4a63}
code{background:#f1f3f6;padding:.1em .35em;border-radius:3px;font-family:Consolas,monospace;font-size:.92em}
pre{background:#f6f8fa;border:1px solid #e1e6eb;border-radius:6px;padding:.8em;overflow:auto;font-size:.86em}
pre code{background:none;padding:0}
table{border-collapse:collapse;width:100%;margin:1em 0;font-size:.92em}
th,td{border:1px solid #d7dde4;padding:.4em .6em;text-align:left;vertical-align:top}
th{background:#eef2f7}
tr:nth-child(even){background:#fafbfc}
a{color:#3157a8;text-decoration:none}
.diagram{margin:1.2em 0;text-align:center}
.diagram svg{max-width:100%;height:auto}
.note{color:#667;font-style:italic}
hr{border:none;border-top:2px solid #e1e6eb;margin:2.5em 0}
"""


def read(path):
    return path.read_text(encoding="utf-8") if path.exists() else f"*(missing {path.name})*"


def md_html(text, mermaid_as):
    """Convert markdown to HTML. mermaid_as: 'div' (for browser render) or
    'strip' (drop the block for the PDF, leaving a note)."""
    if mermaid_as == "div":
        text = re.sub(
            r"```mermaid\n(.*?)```", lambda m: f'<pre class="mermaid">{m.group(1)}</pre>', text, flags=re.S
        )
    else:
        text = re.sub(
            r"```mermaid\n.*?```",
            '<p class="note">[diagram — see the appended architecture pages]</p>',
            text,
            flags=re.S,
        )
    return markdown.markdown(text, extensions=["tables", "fenced_code", "toc", "sane_lists"])


def combined_html(mermaid_as):
    parts = []
    for title, path in SECTIONS:
        parts.append(f"<hr/><h1>{title}</h1>\n" + md_html(read(path), mermaid_as))
    return "\n".join(parts)


def build_html():
    body = combined_html("div")
    # Inline the two SVG diagrams up front so they always render (offline too).
    diagrams = ""
    for name, cap in [("pipeline", "Framework ↔ Talend jobs"), ("job_anatomy", "A generated job at runtime")]:
        svg = read(DIAGRAMS / f"{name}.svg")
        diagrams += f'<h3>{cap}</h3><div class="diagram">{svg}</div>'
    html = f"""<!doctype html><html><head><meta charset="utf-8">
<title>TalendFramework — Documentation</title><style>{CSS}</style>
<script type="module">import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.esm.min.mjs';mermaid.initialize({{startOnLoad:true}});</script>
</head><body>
<h1>TalendFramework — Documentation</h1>
<p class="note">Generated from the markdown in <code>docs/</code>. Inline diagrams render offline; Mermaid blocks render with internet.</p>
<h2>Architecture diagrams</h2>{diagrams}
{body}
</body></html>"""
    out = DOCS / "TalendFramework_Docs.html"
    out.write_text(html, encoding="utf-8")
    print(f"HTML: {out}")


def svg_to_pdf_reader(name):
    svg = read(DIAGRAMS / f"{name}.svg")
    for cls, (fill, stroke) in CLASS_FILL.items():
        svg = svg.replace(f'class="{cls}"', f'fill="{fill}" stroke="{stroke}"')
    tmp = DIAGRAMS / f"_{name}_inline.svg"
    tmp.write_text(svg, encoding="utf-8")
    drawing = svg2rlg(str(tmp))
    buf = io.BytesIO()
    renderPDF.drawToFile(drawing, buf)
    tmp.unlink(missing_ok=True)
    buf.seek(0)
    return PdfReader(buf)


def build_pdf():
    html = (
        f"<html><head><meta charset='utf-8'><style>{CSS}</style></head><body>"
        f"<h1>TalendFramework — Documentation</h1>{combined_html('strip')}</body></html>"
    )
    text_buf = io.BytesIO()
    pisa.CreatePDF(src=html, dest=text_buf, encoding="utf-8")
    text_buf.seek(0)

    writer = PdfWriter()
    for page in PdfReader(text_buf).pages:
        writer.add_page(page)
    # Append the two architecture diagrams as vector pages.
    for name in ("pipeline", "job_anatomy"):
        for page in svg_to_pdf_reader(name).pages:
            writer.add_page(page)

    out = DOCS / "TalendFramework_Docs.pdf"
    with out.open("wb") as fh:
        writer.write(fh)
    print(f"PDF : {out}")


if __name__ == "__main__":
    build_html()
    build_pdf()
