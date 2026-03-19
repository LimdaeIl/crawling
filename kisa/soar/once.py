import base64
import contextlib
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag


# =========================
# Config / Models
# =========================


@dataclass
class Config:
    base_url: str = "https://www.boho.or.kr"
    list_url: str = "https://www.boho.or.kr/kr/bbs/list.do?menuNo=205020&bbsId=B0000133"
    timeout: int = 20
    max_retries: int = 3
    request_sleep_min: float = 0.15
    request_sleep_max: float = 0.35
    output_dir: Path = Path("/tmp")
    verify_ssl: bool = True
    write_pdf: bool = True
    headers: Dict[str, str] = None

    def __post_init__(self):
        if self.headers is None:
            self.headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/146.0.0.0 Safari/537.36"
                )
            }


@dataclass
class PostSummary:
    post_no: int
    title: str
    date: str
    url: str
    ntt_id: str


@dataclass
class PostDetail:
    post_no: int
    title: str
    date: str
    url: str
    content_html: str
    references_html: str
    contact_html: str
    author_html: str


# =========================
# Logging
# =========================


def log_info(message: str) -> None:
    print(f"[INFO] {message}")


def log_warn(message: str) -> None:
    print(f"[WARN] {message}")


def log_error(message: str) -> None:
    print(f"[ERROR] {message}")


# =========================
# Core Helpers
# =========================


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def clean_text(text: Optional[str]) -> str:
    if text is None:
        return ""
    text = text.replace("\xa0", " ")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def escape_html(text: Optional[str]) -> str:
    if text is None:
        return ""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def get_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def get_text_length_from_html(html: str) -> int:
    return len(clean_text(get_soup(html).get_text(" ", strip=True)))


def has_img_in_html(html: str) -> bool:
    return bool(get_soup(html).select("img"))


def has_table_in_html(html: str) -> bool:
    return bool(get_soup(html).select("table"))


def has_meaningful_html(html: str) -> bool:
    if not html:
        return False
    text = clean_text(get_soup(html).get_text(" ", strip=True))
    return bool(text)


def abs_url(base_url: str, url: str) -> str:
    return urljoin(base_url, url)


def extract_ntt_id(url: str) -> str:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    return query.get("nttId", [""])[0]


def guess_mime_from_url(url: str) -> str:
    path = urlparse(url).path.lower()
    if path.endswith(".png"):
        return "image/png"
    if path.endswith(".jpg") or path.endswith(".jpeg"):
        return "image/jpeg"
    if path.endswith(".gif"):
        return "image/gif"
    if path.endswith(".webp"):
        return "image/webp"
    if path.endswith(".bmp"):
        return "image/bmp"
    if path.endswith(".svg"):
        return "image/svg+xml"
    return ""


@contextlib.contextmanager
def suppress_stderr():
    old_stderr = sys.stderr
    try:
        with open(os.devnull, "w", encoding="utf-8") as devnull:
            sys.stderr = devnull
            yield
    finally:
        sys.stderr = old_stderr


# =========================
# Crawler
# =========================


class KisaCrawler:
    def __init__(self, config: Config):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update(config.headers)
        self.image_cache: Dict[str, Tuple[bytes, str]] = {}

    def sleep_briefly(self) -> None:
        time.sleep(
            random.uniform(
                self.config.request_sleep_min,
                self.config.request_sleep_max,
            )
        )

    def request_with_retry(
        self,
        url: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> requests.Response:
        last_exc: Optional[Exception] = None

        for attempt in range(1, self.config.max_retries + 1):
            try:
                self.sleep_briefly()
                response = self.session.get(
                    url,
                    headers=headers,
                    timeout=self.config.timeout,
                    verify=self.config.verify_ssl,
                )
                response.raise_for_status()
                return response
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    time.sleep(0.5 * attempt)
                else:
                    raise last_exc

        raise RuntimeError("Unexpected request retry flow")

    def download_html(self, url: str) -> str:
        response = self.request_with_retry(url)
        response.encoding = response.apparent_encoding or response.encoding
        return response.text

    def fetch_binary_with_mime(self, url: str) -> Tuple[bytes, str]:
        if url in self.image_cache:
            return self.image_cache[url]

        response = self.request_with_retry(
            url,
            headers={"Referer": self.config.base_url},
        )

        mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not mime.startswith("image/"):
            mime = guess_mime_from_url(url)
        if not mime:
            mime = "image/png"

        result = (response.content, mime)
        self.image_cache[url] = result
        return result

    def parse_post_list_page(self, html: str) -> List[PostSummary]:
        soup = get_soup(html)
        posts: List[PostSummary] = []

        for tr in soup.select("tr"):
            row_text = clean_text(tr.get_text(" ", strip=True))
            if not row_text:
                continue

            link = tr.select_one('a[href*="/kr/bbs/view.do"]')
            if not link:
                continue

            href = link.get("href", "").strip()
            title = clean_text(link.get_text(" ", strip=True))

            if not href or "bbsId=B0000133" not in href or not title:
                continue

            post_no_match = re.search(r"\b(\d{3,5})\b", row_text)
            date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", row_text)

            if not post_no_match:
                continue

            full_url = abs_url(self.config.base_url, href)
            posts.append(
                PostSummary(
                    post_no=int(post_no_match.group(1)),
                    title=title,
                    date=date_match.group(1) if date_match else "",
                    url=full_url,
                    ntt_id=extract_ntt_id(full_url),
                )
            )

        unique_map: Dict[int, PostSummary] = {}
        for post in posts:
            unique_map[post.post_no] = post

        result = list(unique_map.values())
        result.sort(key=lambda item: item.post_no, reverse=True)
        return result

    def get_new_posts(self, last_processed_post_no: int) -> List[PostSummary]:
        html = self.download_html(self.config.list_url)
        posts = self.parse_post_list_page(html)
        new_posts = [post for post in posts if post.post_no > last_processed_post_no]
        new_posts.sort(key=lambda item: item.post_no)
        return new_posts

    def pick_img_src(self, img: Tag) -> str:
        candidate_attrs = [
            "src",
            "data-src",
            "data-original",
            "data-lazy-src",
            "data-image",
            "data-url",
        ]

        for attr in candidate_attrs:
            value = img.get(attr, "").strip()
            if value and not value.lower().startswith("javascript:"):
                return value

        for attr in ["srcset", "data-srcset"]:
            srcset = img.get(attr, "").strip()
            if srcset:
                first = srcset.split(",")[0].strip().split(" ")[0].strip()
                if first and not first.lower().startswith("javascript:"):
                    return first

        parent = img.parent
        if parent and parent.name == "picture":
            for source in parent.find_all("source"):
                for attr in ["srcset", "data-srcset"]:
                    srcset = source.get(attr, "").strip()
                    if srcset:
                        first = srcset.split(",")[0].strip().split(" ")[0].strip()
                        if first and not first.lower().startswith("javascript:"):
                            return first

        return ""

    def inline_images_as_data_uri(self, container: Tag) -> None:
        for img in list(container.find_all("img")):
            src = self.pick_img_src(img)
            if not src:
                continue

            src = abs_url(self.config.base_url, src)

            try:
                image_bytes, mime = self.fetch_binary_with_mime(src)
                encoded = base64.b64encode(image_bytes).decode("ascii")
                img["src"] = f"data:{mime};base64,{encoded}"

                for attr in [
                    "data-src",
                    "data-original",
                    "data-lazy-src",
                    "data-image",
                    "data-url",
                    "srcset",
                    "data-srcset",
                    "loading",
                ]:
                    img.attrs.pop(attr, None)

            except Exception:
                img["src"] = src
                img["data-inline-failed"] = "1"

    def cleanup_image_wrappers(self, container: Tag) -> None:
        for img in container.find_all("img"):
            parent = img.parent
            if not parent or not isinstance(parent, Tag):
                continue

            if parent.name in {"p", "span", "div"}:
                style = parent.get("style", "")
                keep_styles = []

                if style:
                    for part in style.split(";"):
                        normalized = part.strip().lower()
                        if normalized.startswith("text-align"):
                            keep_styles.append(part.strip())

                if keep_styles:
                    parent["style"] = "; ".join(keep_styles)
                else:
                    parent.attrs.pop("style", None)

                if "class" in parent.attrs and parent.get("class") in (["0"], "0"):
                    parent.attrs.pop("class", None)

    def normalize_img_attrs(self, container: Tag) -> None:
        for img in container.find_all("img"):
            for attr in [
                "data-src",
                "data-original",
                "data-lazy-src",
                "data-image",
                "data-url",
                "srcset",
                "data-srcset",
                "loading",
            ]:
                img.attrs.pop(attr, None)

            for attr in ["width", "height"]:
                value = img.get(attr)
                if value and str(value).strip() in {"0", "0px"}:
                    img.attrs.pop(attr, None)

            style = img.get("style", "")
            extra_style = "display:block; max-width:100%; height:auto;"
            img["style"] = (
                f"{style.rstrip(';')}; {extra_style}" if style else extra_style
            )

    def extract_title_from_board(self, board: Tag) -> str:
        selectors = [".subject h3", ".subject .tit", "h3", "h2", "h1"]
        for selector in selectors:
            node = board.select_one(selector)
            if node:
                text = clean_text(node.get_text(" ", strip=True))
                if text:
                    return text
        return ""

    def extract_date_from_board(self, board: Tag) -> str:
        selectors = [".subject .date", ".date"]
        for selector in selectors:
            node = board.select_one(selector)
            if node:
                text = clean_text(node.get_text(" ", strip=True))
                match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
                if match:
                    return match.group(1)

        full_text = clean_text(board.get_text("\n", strip=True))
        match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", full_text)
        return match.group(1) if match else ""

    def remove_layout_noise(self, board: Tag) -> None:
        selectors_to_remove = [
            "script",
            "style",
            "noscript",
            "iframe",
            ".share",
            ".btnsWrap",
            ".btn-wrap",
            ".btn_wrap",
            ".btnArea",
            ".btn-area",
            ".page_ctrl",
            ".page-ctrl",
            ".prevNext",
            ".prev-next",
            ".bbs--pager",
            ".pager",
            ".sns",
            ".layerPop",
            "#mask",
            ".click",
        ]

        for selector in selectors_to_remove:
            for node in board.select(selector):
                node.decompose()

        for node in board.find_all(True):
            text = clean_text(node.get_text(" ", strip=True))
            if node.name == "button":
                node.decompose()
                continue
            if text in {"네이버", "닫기", "목록으로", "이전글", "다음글", "상단으로"}:
                node.decompose()

    def absolutize_links(self, container: Tag) -> None:
        for anchor in container.find_all("a"):
            href = anchor.get("href")
            if href:
                anchor["href"] = abs_url(self.config.base_url, href)

    def normalize_tables(self, container: Tag) -> None:
        for table in container.find_all("table"):
            classes = table.get("class", [])
            if not isinstance(classes, list):
                classes = [classes]
            table["class"] = list(set(classes + ["kisa-table"]))

    def pick_main_body(self, board: Tag) -> Optional[Tag]:
        selectors = [
            ".bbs--view",
            ".view",
            ".view_cont",
            ".view-contents",
            ".board_view",
            ".board-view",
            ".content",
        ]
        for selector in selectors:
            node = board.select_one(selector)
            if node:
                return node
        return None

    def pick_footer_candidates(self, board: Tag) -> List[Tag]:
        candidates: List[Tag] = []
        for node in board.find_all(["div", "section", "article", "ul", "dl", "p"]):
            text = clean_text(node.get_text(" ", strip=True))
            if not text:
                continue
            if any(keyword in text for keyword in ["참고사이트", "문의사항", "작성"]):
                candidates.append(node)
        return candidates

    def split_body_and_footer(self, content_html: str) -> Dict[str, str]:
        soup = get_soup(content_html)
        root = soup.find()

        if root is None:
            return {
                "body_html": content_html,
                "references_html": "",
                "contact_html": "",
                "author_html": "",
            }

        bucket_map = {
            "참고사이트": "references_html",
            "문의사항": "contact_html",
            "작성": "author_html",
        }

        body_nodes = []
        current_bucket = None
        bucket_nodes = {
            "references_html": [],
            "contact_html": [],
            "author_html": [],
        }

        children = list(root.children)

        for node in children:
            if isinstance(node, NavigableString):
                text = clean_text(str(node))
                if not text:
                    continue

                if current_bucket:
                    bucket_nodes[current_bucket].append(str(node))
                else:
                    body_nodes.append(str(node))
                continue

            text = clean_text(node.get_text(" ", strip=True))
            matched_bucket = None

            for label, bucket in bucket_map.items():
                if text.startswith(label):
                    matched_bucket = bucket
                    break

            if matched_bucket:
                current_bucket = matched_bucket
                bucket_nodes[current_bucket].append(str(node))
                continue

            if current_bucket:
                bucket_nodes[current_bucket].append(str(node))
            else:
                body_nodes.append(str(node))

        return {
            "body_html": "".join(body_nodes).strip(),
            "references_html": "".join(bucket_nodes["references_html"]).strip(),
            "contact_html": "".join(bucket_nodes["contact_html"]).strip(),
            "author_html": "".join(bucket_nodes["author_html"]).strip(),
        }

    def remove_trailing_noise_html(self, content_html: str) -> str:
        if not content_html:
            return content_html

        soup = get_soup(content_html)
        root = soup.find()

        if root is None:
            return content_html

        trailing_noise = {"네이버", "닫기", "목록으로"}

        changed = True
        while changed:
            changed = False
            tags = root.find_all(["p", "div", "span", "a", "li"])
            if not tags:
                break

            last = tags[-1]
            text = clean_text(last.get_text(" ", strip=True))
            if text in trailing_noise:
                last.decompose()
                changed = True

        return str(root)

    def build_fallback_html_from_lines(
        self, soup: BeautifulSoup, title: str, date: str
    ) -> str:
        lines = [clean_text(line) for line in soup.get_text("\n").splitlines()]
        lines = [line for line in lines if line]

        start_idx = 0
        if title:
            for index, line in enumerate(lines):
                if line == title:
                    start_idx = index + 1
                    break

        stop_words = [
            "공유하기",
            "이전 글",
            "다음 글",
            "목록으로",
            "상단으로",
            "네이버",
            "닫기",
        ]
        body_lines = []

        for line in lines[start_idx:]:
            if line in stop_words:
                break
            if title and line == title:
                continue
            if date and line == date:
                continue
            body_lines.append(line)

        html_parts = []

        for line in body_lines:
            if line.startswith("□"):
                html_parts.append(f'<h2 class="kisa-section">{escape_html(line)}</h2>')
            elif re.match(r"^[oO]\s+", line):
                html_parts.append(f'<p class="bullet">{escape_html(line)}</p>')
            elif re.match(r"^[\-•①②③④⑤⑥⑦]", line):
                html_parts.append(f'<p class="sub-bullet">{escape_html(line)}</p>')
            else:
                html_parts.append(f"<p>{escape_html(line)}</p>")

        return "\n".join(html_parts)

    def prepare_main_body_html(self, main_body: Tag) -> str:
        body_clone = get_soup(str(main_body)).find()
        if body_clone is None:
            return ""

        self.absolutize_links(body_clone)
        self.normalize_tables(body_clone)
        self.inline_images_as_data_uri(body_clone)
        self.cleanup_image_wrappers(body_clone)
        self.normalize_img_attrs(body_clone)

        return str(body_clone)

    def should_use_fallback(self, content_html: str) -> bool:
        body_length = get_text_length_from_html(content_html)
        has_images = has_img_in_html(content_html)
        has_tables = has_table_in_html(content_html)
        return body_length < 50 and not has_images and not has_tables

    def extract_post_detail(
        self, detail_html: str, source_url: str, post_no: int
    ) -> PostDetail:
        soup = get_soup(detail_html)

        board = soup.select_one("div.board")
        if board is None:
            board = soup

        board_parsed = get_soup(str(board))
        board_root = board_parsed.find() or board_parsed

        self.remove_layout_noise(board_root)

        title = self.extract_title_from_board(board_root)
        date = self.extract_date_from_board(board_root)

        main_body = self.pick_main_body(board_root)
        content_html = ""

        if main_body is not None:
            content_html = self.prepare_main_body_html(main_body)

        if self.should_use_fallback(content_html):
            content_html = self.build_fallback_html_from_lines(soup, title, date)

        content_html = self.remove_trailing_noise_html(content_html)
        split_result = self.split_body_and_footer(content_html)

        references_html = split_result["references_html"]
        contact_html = split_result["contact_html"]
        author_html = split_result["author_html"]

        if not (references_html or contact_html or author_html):
            footer_candidates = self.pick_footer_candidates(board_root)
            merged = "\n".join(str(node) for node in footer_candidates)

            if merged.strip():
                fallback_split = self.split_body_and_footer(merged)
                references_html = fallback_split["references_html"]
                contact_html = fallback_split["contact_html"]
                author_html = fallback_split["author_html"]

        return PostDetail(
            post_no=post_no,
            title=title,
            date=date,
            url=source_url,
            content_html=split_result["body_html"],
            references_html=references_html,
            contact_html=contact_html,
            author_html=author_html,
        )

    def is_valid_post_content(self, content_html: str) -> bool:
        body_length = get_text_length_from_html(content_html)
        return (
            body_length >= 20
            or has_img_in_html(content_html)
            or has_table_in_html(content_html)
        )

    def collect_post_details(self, posts: List[PostSummary]) -> List[PostDetail]:
        results: List[PostDetail] = []

        for post in posts:
            log_info(f"상세 수집: {post.post_no} - {post.title}")

            try:
                html = self.download_html(post.url)
                detail = self.extract_post_detail(html, post.url, post.post_no)

                if not self.is_valid_post_content(detail.content_html):
                    log_warn(f"본문 추출이 너무 짧아서 제외: {post.post_no}")
                    continue

                if not detail.title:
                    detail.title = post.title
                if not detail.date:
                    detail.date = post.date

                results.append(detail)

            except Exception as exc:
                log_error(f"게시물 {post.post_no} 처리 실패: {exc}")

        return results


# =========================
# Report Builder
# =========================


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


def write_report_files(
    posts: List[PostDetail],
    output_dir: Path,
    write_pdf: bool = True,
) -> Tuple[Path, Optional[Path], Optional[str]]:
    ensure_dir(output_dir)

    now_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    html_path = output_dir / f"KISA_보안공지_{now_str}.html"
    pdf_path = output_dir / f"KISA_보안공지_{now_str}.pdf"

    html_string = build_report_html(posts)
    html_path.write_text(html_string, encoding="utf-8")

    pdf_error = None
    generated_pdf_path: Optional[Path] = None

    if write_pdf:
        try:
            from weasyprint import HTML

            with suppress_stderr():
                HTML(string=html_string, base_url="https://www.boho.or.kr").write_pdf(
                    str(pdf_path)
                )
            generated_pdf_path = pdf_path
        except Exception as exc:
            pdf_error = str(exc)
            log_error(f"PDF 생성 실패: {exc}")

    return html_path, generated_pdf_path, pdf_error


# =========================
# Runner
# =========================


def build_result_posts(posts: List[PostDetail]) -> List[Dict[str, Any]]:
    return [
        {
            "post_no": post.post_no,
            "title": post.title,
            "date": post.date,
            "url": post.url,
        }
        for post in posts
    ]


def run_job(
    last_processed_post_no: int, output_dir: str = "/tmp", write_pdf: bool = True
) -> Dict[str, Any]:
    config = Config(
        output_dir=Path(output_dir),
        write_pdf=write_pdf,
    )
    crawler = KisaCrawler(config)

    log_info("KISA 보안공지 크롤링 시작")
    log_info(f"마지막 처리 게시물 번호: {last_processed_post_no}")

    new_posts = crawler.get_new_posts(last_processed_post_no)

    if not new_posts:
        return {
            "success": True,
            "message": "신규 게시물이 없습니다.",
            "new_post_count": 0,
            "latest_post_no": last_processed_post_no,
            "html_path": "",
            "pdf_path": "",
            "pdf_generated": False,
            "pdf_error": "",
            "email_summary_html": "",
            "posts": [],
        }

    detailed_posts = crawler.collect_post_details(new_posts)

    if not detailed_posts:
        return {
            "success": False,
            "message": "신규 게시물은 있었지만 본문 추출에 모두 실패했습니다.",
            "new_post_count": 0,
            "latest_post_no": last_processed_post_no,
            "html_path": "",
            "pdf_path": "",
            "pdf_generated": False,
            "pdf_error": "",
            "email_summary_html": "",
            "posts": [],
        }

    html_path, pdf_path, pdf_error = write_report_files(
        detailed_posts,
        config.output_dir,
        write_pdf=config.write_pdf,
    )

    latest_post_no = max(post.post_no for post in detailed_posts)
    email_summary_html = build_email_summary_html(detailed_posts)

    return {
        "success": True,
        "message": "완료",
        "new_post_count": len(detailed_posts),
        "latest_post_no": latest_post_no,
        "html_path": str(html_path),
        "pdf_path": str(pdf_path) if pdf_path else "",
        "pdf_generated": bool(pdf_path),
        "pdf_error": pdf_error or "",
        "email_summary_html": email_summary_html,
        "posts": build_result_posts(detailed_posts),
    }


# =========================
# FortiSOAR Entry
# =========================
#
# 아래 값은 FortiSOAR 플레이북에서 변수로 치환해서 넣으면 됩니다.
# 예:
# last_processed_post_no = {{vars.last_processed_post_no}}
# output_dir = "/tmp"
# write_pdf = True

last_processed_post_no = 2380
output_dir = "/tmp"
write_pdf = True

result = run_job(
    last_processed_post_no=last_processed_post_no,
    output_dir=output_dir,
    write_pdf=write_pdf,
)

print(json.dumps(result, ensure_ascii=False, indent=2))
result
