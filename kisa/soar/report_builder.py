import contextlib
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import List, Tuple

from crawler import PostDetail


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def escape_html(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def has_meaningful_html(html: str) -> bool:
    return bool(html and html.strip())


def build_post_footer_blocks(post: PostDetail) -> str:
    footer_blocks = []

    if has_meaningful_html(post.references_html):
        footer_blocks.append(
            f"""
            <section class="meta-block">
                <h3 class="meta-title">참고사이트</h3>
                <div class="meta-content">{post.references_html}</div>
            </section>
            """
        )

    if has_meaningful_html(post.contact_html):
        footer_blocks.append(
            f"""
            <section class="meta-block">
                <h3 class="meta-title">문의사항</h3>
                <div class="meta-content">{post.contact_html}</div>
            </section>
            """
        )

    if has_meaningful_html(post.author_html):
        footer_blocks.append(
            f"""
            <section class="meta-block">
                <h3 class="meta-title">작성</h3>
                <div class="meta-content">{post.author_html}</div>
            </section>
            """
        )

    footer_blocks.append(
        f"""
        <section class="meta-block origin-link-block">
            <h3 class="meta-title">원문 링크</h3>
            <div class="meta-content">
                <a href="{post.url}">{escape_html(post.url)}</a>
            </div>
        </section>
        """
    )

    return "".join(footer_blocks)


def build_email_summary_html(posts: List[PostDetail]) -> str:
    items = []
    for post in posts:
        items.append(
            f"""
            <li style="margin-bottom:10px;">
                <div><strong>{escape_html(post.title)}</strong></div>
                <div>{escape_html(post.date or "-")}</div>
                <div><a href="{post.url}">{escape_html(post.url)}</a></div>
            </li>
            """
        )

    return f"""
    <div>
        <p>KISA 보안공지 신규 게시물이 등록되어 보고서를 첨부합니다.</p>
        <ul>
            {''.join(items)}
        </ul>
    </div>
    """


def build_report_html(posts: List[PostDetail]) -> str:
    sections = []

    for index, post in enumerate(posts):
        section_class = "post-section first-post" if index == 0 else "post-section"
        footer_html = build_post_footer_blocks(post)

        sections.append(
            f"""
            <section class="{section_class}">
                <div class="notice-card">
                    <header class="notice-header">
                        <div class="notice-brand">KISA보안공지</div>
                        <div class="notice-title-row">
                            <h1 class="notice-title">{escape_html(post.title)}</h1>
                            <div class="notice-date">{escape_html(post.date or "-")}</div>
                        </div>
                    </header>

                    <article class="notice-body">
                        {post.content_html}
                    </article>

                    <footer class="notice-footer">
                        {footer_html}
                    </footer>
                </div>
            </section>
            """
        )

    return f"""
<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="utf-8">
    <title>KISA 보안공지 신규 게시물 {len(posts)}건 보고서</title>
    <style>
        @page {{
            size: A4;
            margin: 12mm;
        }}

        html, body {{
            font-family: "Malgun Gothic", "맑은 고딕", sans-serif;
            font-size: 10.5pt;
            line-height: 1.6;
            color: #222;
            word-break: keep-all;
            background: #fff;
        }}

        body {{
            margin: 0;
            padding: 0;
        }}

        .cover {{
            margin-bottom: 12mm;
            padding: 0;
            border: 1px solid #d9e1ea;
            background: linear-gradient(180deg, #f7fafc 0%, #ffffff 100%);
        }}

        .cover-topbar {{
            height: 10px;
            background: linear-gradient(90deg, #10233f 0%, #2457c5 100%);
        }}

        .cover-header {{
            padding: 12mm;
        }}

        .cover-kicker {{
            font-size: 8.5pt;
            font-weight: 700;
            letter-spacing: 0.08em;
            text-transform: uppercase;
            color: #2457c5;
            margin-bottom: 4mm;
        }}

        .cover h1 {{
            margin: 0 0 3mm 0;
            font-size: 24pt;
            line-height: 1.25;
            font-weight: 800;
            color: #10233f;
        }}

        .cover-subtitle {{
            margin: 0;
            font-size: 10.5pt;
            line-height: 1.6;
            color: #4b5563;
        }}

        .post-section {{
            page-break-before: always;
        }}

        .first-post {{
            page-break-before: auto;
        }}

        .notice-card {{
            border: 1px solid #d6dde6;
            background: #fff;
        }}

        .notice-header {{
            padding: 10mm 12mm 6mm 12mm;
            border-bottom: 1px solid #d7d7d7;
            background: #fafafa;
        }}

        .notice-brand {{
            font-size: 8pt;
            color: #777;
            margin-bottom: 5mm;
        }}

        .notice-title-row {{
            display: flex;
            align-items: flex-start;
            justify-content: space-between;
            gap: 8mm;
        }}

        .notice-title {{
            margin: 0;
            font-size: 20pt;
            line-height: 1.3;
            font-weight: 800;
            color: #10233f;
            flex: 1 1 auto;
        }}

        .notice-date {{
            flex: 0 0 auto;
            margin-top: 1.5mm;
            text-align: right;
            font-size: 9.5pt;
            color: #444;
            white-space: nowrap;
        }}

        .notice-body {{
            padding: 9mm 12mm 8mm 12mm;
            font-size: 10.5pt;
        }}

        .notice-footer {{
            border-top: 1px solid #d7d7d7;
            background: #fafafa;
        }}

        .meta-block {{
            padding: 6mm 12mm;
            border-top: 1px solid #e4e4e4;
        }}

        .meta-block:first-child {{
            border-top: none;
        }}

        .meta-title {{
            margin: 0 0 2.5mm 0;
            font-size: 10.5pt;
            font-weight: 700;
            color: #333;
        }}

        .meta-content {{
            font-size: 10pt;
        }}

        .origin-link-block a {{
            overflow-wrap: anywhere;
        }}

        .notice-body h1,
        .notice-body h2,
        .notice-body h3,
        .notice-body h4,
        .notice-body .kisa-section {{
            margin-top: 6mm;
            margin-bottom: 2mm;
            font-size: 11.5pt;
            font-weight: 700;
        }}

        .notice-body p,
        .notice-body div,
        .notice-body li,
        .notice-body dd,
        .notice-body dt {{
            margin-top: 0;
            margin-bottom: 2.2mm;
        }}

        .notice-body .bullet {{
            margin-left: 0;
            font-weight: 500;
        }}

        .notice-body .sub-bullet {{
            margin-left: 4mm;
        }}

        .notice-body ul,
        .notice-body ol,
        .meta-content ul,
        .meta-content ol {{
            margin-top: 2mm;
            margin-bottom: 2mm;
            padding-left: 6mm;
        }}

        .notice-body img {{
            display: block;
            max-width: 100%;
            height: auto;
            margin: 4mm auto;
            page-break-inside: avoid;
        }}

        .notice-body table,
        .notice-body .kisa-table {{
            width: 100%;
            border-collapse: collapse;
            table-layout: fixed;
            margin: 4mm 0 5mm 0;
            font-size: 9pt;
        }}

        .notice-body th,
        .notice-body td {{
            border: 1px solid #bfc7d1;
            padding: 2mm;
            vertical-align: top;
            word-break: break-word;
        }}

        .notice-body th {{
            background: #edf1f5;
            font-weight: 700;
        }}

        a {{
            color: #2457c5;
            text-decoration: underline;
            overflow-wrap: anywhere;
        }}

        pre, code {{
            white-space: pre-wrap;
            word-break: break-word;
        }}
    </style>
</head>
<body>
    <section class="cover">
        <div class="cover-topbar"></div>
        <div class="cover-header">
            <div class="cover-kicker">Security Monitoring Report</div>
            <h1>KISA 보안공지 신규 게시물 {len(posts)}건 보고서</h1>
            <p class="cover-subtitle">
                KISA 보안공지 게시판의 신규 등록 게시물 결과 문서입니다.
            </p>
        </div>
    </section>

    {''.join(sections)}
</body>
</html>
"""


@contextlib.contextmanager
def suppress_stderr():
    old_stderr = sys.stderr
    try:
        with open(os.devnull, "w", encoding="utf-8") as devnull:
            sys.stderr = devnull
            yield
    finally:
        sys.stderr = old_stderr


def write_report_files(
    posts: List[PostDetail],
    output_dir: Path,
    write_pdf: bool = True,
) -> Tuple[Path, Path]:
    ensure_dir(output_dir)

    now_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    html_path = output_dir / f"KISA_보안공지_{now_str}.html"
    pdf_path = output_dir / f"KISA_보안공지_{now_str}.pdf"

    html_string = build_report_html(posts)
    html_path.write_text(html_string, encoding="utf-8")

    if write_pdf:
        from weasyprint import HTML
        with suppress_stderr():
            HTML(string=html_string, base_url="https://www.boho.or.kr").write_pdf(str(pdf_path))

    return html_path, pdf_path