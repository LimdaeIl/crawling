import base64
import random
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

from config import Config
from logger import log_error, log_info, log_warn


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


class KisaCrawler:
    def __init__(self, config: Config):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update(config.headers)
        self.image_cache: Dict[str, Tuple[bytes, str]] = {}

    def clean_text(self, text: Optional[str]) -> str:
        if text is None:
            return ""
        text = text.replace("\xa0", " ")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def escape_html(self, text: Optional[str]) -> str:
        if text is None:
            return ""
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def abs_url(self, url: str) -> str:
        return urljoin(self.config.base_url, url)

    def sleep_briefly(self) -> None:
        time.sleep(
            random.uniform(
                self.config.request_sleep_min,
                self.config.request_sleep_max,
            )
        )

    def get_soup(self, html: str) -> BeautifulSoup:
        return BeautifulSoup(html, "lxml")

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

    def extract_ntt_id(self, url: str) -> str:
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        return query.get("nttId", [""])[0]

    def guess_mime_from_url(self, url: str) -> str:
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

    def fetch_binary_with_mime(self, url: str) -> Tuple[bytes, str]:
        if url in self.image_cache:
            return self.image_cache[url]

        response = self.request_with_retry(
            url,
            headers={"Referer": self.config.base_url},
        )

        mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not mime.startswith("image/"):
            mime = self.guess_mime_from_url(url)
        if not mime:
            mime = "image/png"

        result = (response.content, mime)
        self.image_cache[url] = result
        return result

    def parse_post_list_page(self, html: str) -> List[PostSummary]:
        soup = self.get_soup(html)
        posts: List[PostSummary] = []

        for tr in soup.select("tr"):
            row_text = self.clean_text(tr.get_text(" ", strip=True))
            if not row_text:
                continue

            link = tr.select_one('a[href*="/kr/bbs/view.do"]')
            if not link:
                continue

            href = link.get("href", "").strip()
            title = self.clean_text(link.get_text(" ", strip=True))

            if not href or "bbsId=B0000133" not in href or not title:
                continue

            post_no_match = re.search(r"\b(\d{3,5})\b", row_text)
            date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", row_text)

            if not post_no_match:
                continue

            full_url = self.abs_url(href)
            posts.append(
                PostSummary(
                    post_no=int(post_no_match.group(1)),
                    title=title,
                    date=date_match.group(1) if date_match else "",
                    url=full_url,
                    ntt_id=self.extract_ntt_id(full_url),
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

            src = self.abs_url(src)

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
                text = self.clean_text(node.get_text(" ", strip=True))
                if text:
                    return text
        return ""

    def extract_date_from_board(self, board: Tag) -> str:
        selectors = [".subject .date", ".date"]
        for selector in selectors:
            node = board.select_one(selector)
            if node:
                text = self.clean_text(node.get_text(" ", strip=True))
                match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
                if match:
                    return match.group(1)

        full_text = self.clean_text(board.get_text("\n", strip=True))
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
            text = self.clean_text(node.get_text(" ", strip=True))
            if node.name == "button":
                node.decompose()
                continue
            if text in {"네이버", "닫기", "목록으로", "이전글", "다음글", "상단으로"}:
                node.decompose()

    def absolutize_links(self, container: Tag) -> None:
        for anchor in container.find_all("a"):
            href = anchor.get("href")
            if href:
                anchor["href"] = self.abs_url(href)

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
            text = self.clean_text(node.get_text(" ", strip=True))
            if not text:
                continue
            if any(keyword in text for keyword in ["참고사이트", "문의사항", "작성"]):
                candidates.append(node)

        return candidates

    def split_body_and_footer(self, content_html: str) -> Dict[str, str]:
        soup = self.get_soup(content_html)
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
                text = self.clean_text(str(node))
                if not text:
                    continue

                if current_bucket:
                    bucket_nodes[current_bucket].append(str(node))
                else:
                    body_nodes.append(str(node))
                continue

            text = self.clean_text(node.get_text(" ", strip=True))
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

        soup = self.get_soup(content_html)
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
            text = self.clean_text(last.get_text(" ", strip=True))
            if text in trailing_noise:
                last.decompose()
                changed = True

        return str(root)

    def build_fallback_html_from_lines(
        self, soup: BeautifulSoup, title: str, date: str
    ) -> str:
        lines = [self.clean_text(line) for line in soup.get_text("\n").splitlines()]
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
                html_parts.append(
                    f'<h2 class="kisa-section">{self.escape_html(line)}</h2>'
                )
            elif re.match(r"^[oO]\s+", line):
                html_parts.append(f'<p class="bullet">{self.escape_html(line)}</p>')
            elif re.match(r"^[\-•①②③④⑤⑥⑦]", line):
                html_parts.append(f'<p class="sub-bullet">{self.escape_html(line)}</p>')
            else:
                html_parts.append(f"<p>{self.escape_html(line)}</p>")

        return "\n".join(html_parts)

    def prepare_main_body_html(self, main_body: Tag) -> str:
        body_clone = self.get_soup(str(main_body)).find()
        if body_clone is None:
            return ""

        self.absolutize_links(body_clone)
        self.normalize_tables(body_clone)
        self.inline_images_as_data_uri(body_clone)
        self.cleanup_image_wrappers(body_clone)
        self.normalize_img_attrs(body_clone)

        return str(body_clone)

    def get_text_length_from_html(self, html: str) -> int:
        return len(self.clean_text(self.get_soup(html).get_text(" ", strip=True)))

    def has_img_in_html(self, html: str) -> bool:
        return bool(self.get_soup(html).select("img"))

    def has_table_in_html(self, html: str) -> bool:
        return bool(self.get_soup(html).select("table"))

    def should_use_fallback(self, content_html: str) -> bool:
        body_length = self.get_text_length_from_html(content_html)
        has_images = self.has_img_in_html(content_html)
        has_tables = self.has_table_in_html(content_html)
        return body_length < 50 and not has_images and not has_tables

    def extract_post_detail(
        self, detail_html: str, source_url: str, post_no: int
    ) -> PostDetail:
        soup = self.get_soup(detail_html)

        board = soup.select_one("div.board")
        if board is None:
            board = soup

        board_parsed = self.get_soup(str(board))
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
        body_length = self.get_text_length_from_html(content_html)
        return (
            body_length >= 20
            or self.has_img_in_html(content_html)
            or self.has_table_in_html(content_html)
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
