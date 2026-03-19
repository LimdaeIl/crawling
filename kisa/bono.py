import os
import re
import sys
import time
import base64
import random
import contextlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse, parse_qs


# WeasyPrint, MSYS2 런타임 설정
MSYS2_ROOT = Path(r"C:\msys64\ucrt64")
MSYS2_BIN = MSYS2_ROOT / "bin"
MSYS2_ETC_FONTS = MSYS2_ROOT / "etc" / "fonts"
MSYS2_SHARE = MSYS2_ROOT / "share"

if not MSYS2_BIN.exists():
    raise FileNotFoundError("MSYS2 bin 경로가 없습니다: {0}".format(MSYS2_BIN))

os.environ["WEASYPRINT_DLL_DIRECTORIES"] = str(MSYS2_BIN)
os.environ["PATH"] = str(MSYS2_BIN) + os.pathsep + os.environ.get("PATH", "")
os.environ["FONTCONFIG_FILE"] = str(MSYS2_ETC_FONTS / "fonts.conf")
os.environ["FONTCONFIG_PATH"] = str(MSYS2_ETC_FONTS)
os.environ["XDG_DATA_DIRS"] = str(MSYS2_SHARE)

if hasattr(os, "add_dll_directory"):
    os.add_dll_directory(str(MSYS2_BIN))

import requests
from bs4 import BeautifulSoup, Tag, NavigableString
from weasyprint import HTML


# 목록 페이지에서 얻은 게시물 요약 정보 클래스
@dataclass
class PostSummary:
    post_no: int
    title: str
    date: str
    url: str
    ntt_id: str


# 상세 페이지에서 얻은 게시물 상세 정보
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


# 크롤링 URL
BASE_URL = "https://www.boho.or.kr"
LIST_URL = "https://www.boho.or.kr/kr/bbs/list.do?menuNo=205020&bbsId=B0000133"

# 모듈 레코드 안에 가장 최근 값
LAST_PROCESSED_POST_NO = 2380

# 저장할 경로
OUTPUT_DIR = Path(r"C:\github\crawling\kisa\temp")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/146.0.0.0 Safari/537.36"
    )
}

TIMEOUT = 20
MAX_RETRIES = 3
REQUEST_SLEEP_MIN = 0.15
REQUEST_SLEEP_MAX = 0.35

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

# 같은 이미지 URL을 여러 번 요청하지 않도록 캐시
IMAGE_CACHE = {}  # type: Dict[str, Tuple[bytes, str]]


# 공통 유틸 함수들 모음
# 폴더가 없으면 생성합니다.
def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


# 텍스트의 공백과 줄바꿈을 정리합니다.
def clean_text(text: Optional[str]) -> str:
    if text is None:
        return ""

    text = text.replace("\xa0", " ")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# HTML에 안전하게 넣기 위해 특수문자를 치환합니다.
def escape_html(text: Optional[str]) -> str:
    if text is None:
        return ""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# 상대 경로를 절대 URL로 바꿉니다.
def abs_url(url: str) -> str:
    return urljoin(BASE_URL, url)


# 서버에 너무 빠르게 요청하지 않도록 잠깐 대기합니다.
def sleep_briefly() -> None:
    time.sleep(random.uniform(REQUEST_SLEEP_MIN, REQUEST_SLEEP_MAX))


# HTML 문자열을 BeautifulSoup 객체로 바꿉니다.
def get_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


# HTML 안의 텍스트 길이를 계산합니다.
def get_text_length_from_html(html: str) -> int:
    return len(clean_text(get_soup(html).get_text(" ", strip=True)))


# HTML 안에 이미지 태그가 있는지 확인합니다.
def has_img_in_html(html: str) -> bool:
    return bool(get_soup(html).select("img"))


# HTML 안에 표 태그가 있는지 확인합니다.
def has_table_in_html(html: str) -> bool:
    return bool(get_soup(html).select("table"))


# HTML 안에 의미 있는 텍스트가 있는지 확인합니다.
def has_meaningful_html(html: str) -> bool:
    if not html:
        return False
    text = clean_text(get_soup(html).get_text(" ", strip=True))
    return bool(text)


# HTTP 요청 함수들
# 재시도 기능이 포함된 공통 GET 요청 함수입니다.
def request_with_retry(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = TIMEOUT,
) -> requests.Response:
    last_exc = None  # type: Optional[Exception]

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            sleep_briefly()
            response = SESSION.get(url, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < MAX_RETRIES:
                time.sleep(0.5 * attempt)
            else:
                raise last_exc


# 웹 페이지의 HTML을 문자열로 다운로드합니다.
def download_html(url: str) -> str:
    response = request_with_retry(url)
    response.encoding = response.apparent_encoding or response.encoding
    return response.text


# 파일이나 이미지의 바이너리 데이터를 다운로드합니다.
def download_bytes(url: str) -> bytes:
    response = request_with_retry(url)
    return response.content


# URL, MIME 관련 함수들
# 게시물 URL에서 nttId 값을 추출합니다.
def extract_ntt_id(url: str) -> str:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    return query.get("nttId", [""])[0]


# URL 확장자를 보고 이미지 MIME 타입을 추측합니다.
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


# 이미지를 다운로드하고 MIME 타입도 함께 반환합니다.
def fetch_binary_with_mime(url: str) -> Tuple[bytes, str]:
    if url in IMAGE_CACHE:
        return IMAGE_CACHE[url]

    response = request_with_retry(
        url,
        headers={"Referer": BASE_URL},
    )

    mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if not mime.startswith("image/"):
        mime = guess_mime_from_url(url)
    if not mime:
        mime = "image/png"

    result = (response.content, mime)
    IMAGE_CACHE[url] = result
    return result


# 목록 페이지 파싱 함수들
# 목록 페이지 HTML에서 게시물 요약 목록을 추출합니다.
def parse_post_list_page(html: str) -> List[PostSummary]:
    soup = get_soup(html)
    posts = []  # type: List[PostSummary]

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

        full_url = abs_url(href)
        posts.append(
            PostSummary(
                post_no=int(post_no_match.group(1)),
                title=title,
                date=date_match.group(1) if date_match else "",
                url=full_url,
                ntt_id=extract_ntt_id(full_url),
            )
        )

    # 게시물 번호 기준으로 중복 제거
    unique_map = {}  # type: Dict[int, PostSummary]
    for post in posts:
        unique_map[post.post_no] = post

    result = list(unique_map.values())
    result.sort(key=lambda item: item.post_no, reverse=True)
    return result


# 마지막 처리 번호보다 큰 신규 게시물만 추려냅니다.
def get_new_posts(last_processed_post_no: int) -> List[PostSummary]:
    html = download_html(LIST_URL)
    posts = parse_post_list_page(html)

    new_posts = [post for post in posts if post.post_no > last_processed_post_no]
    new_posts.sort(key=lambda item: item.post_no)
    return new_posts


# 이미지 처리 함수들
# img 태그에서 실제 이미지 URL로 보이는 값을 찾습니다.
def pick_img_src(img: Tag) -> str:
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


# 본문 안의 이미지들을 base64 data URI로 바꿉니다.
def inline_images_as_data_uri(container: Tag) -> None:
    for img in list(container.find_all("img")):
        src = pick_img_src(img)
        if not src:
            continue

        src = abs_url(src)

        try:
            image_bytes, mime = fetch_binary_with_mime(src)
            encoded = base64.b64encode(image_bytes).decode("ascii")
            img["src"] = "data:{0};base64,{1}".format(mime, encoded)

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
            # 실패해도 이미지를 지우지 않고 원래 주소를 남겨둡니다.
            img["src"] = src
            img["data-inline-failed"] = "1"


# 크롤링한 이미지 부모 태그의 과한 스타일을 정리합니다.
def cleanup_image_wrappers(container: Tag) -> None:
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


# img 태그의 불필요한 속성을 제거하고 표시 스타일을 통일합니다.
def normalize_img_attrs(container: Tag) -> None:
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
            "{0}; {1}".format(style.rstrip(";"), extra_style) if style else extra_style
        )


# 상세 페이지 파싱 보조 함수
# 상세 페이지에서 제목을 찾습니다.
def extract_title_from_board(board: Tag) -> str:
    selectors = [
        ".subject h3",
        ".subject .tit",
        "h3",
        "h2",
        "h1",
    ]

    for selector in selectors:
        node = board.select_one(selector)
        if node:
            text = clean_text(node.get_text(" ", strip=True))
            if text:
                return text

    return ""


# 상세 페이지에서 날짜를 찾습니다.
def extract_date_from_board(board: Tag) -> str:
    selectors = [
        ".subject .date",
        ".date",
    ]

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


# 공유 버튼, 스크립트 같은 불필요한 레이아웃 요소를 제거합니다.
def remove_layout_noise(board: Tag) -> None:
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


# 본문 안의 링크를 모두 절대 URL로 바꿉니다.
def absolutize_links(container: Tag) -> None:
    for anchor in container.find_all("a"):
        href = anchor.get("href")
        if href:
            anchor["href"] = abs_url(href)


# 표 태그에 보고서용 공통 클래스를 붙입니다.
def normalize_tables(container: Tag) -> None:
    for table in container.find_all("table"):
        classes = table.get("class", [])
        if not isinstance(classes, list):
            classes = [classes]
        table["class"] = list(set(classes + ["kisa-table"]))


# 상세 페이지에서 실제 본문으로 보이는 영역을 찾습니다.
def pick_main_body(board: Tag) -> Optional[Tag]:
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


# 참고사이트, 문의사항, 작성 영역처럼 보이는 후보를 찾습니다.
def pick_footer_candidates(board: Tag) -> List[Tag]:
    candidates = []  # type: List[Tag]

    for node in board.find_all(["div", "section", "article", "ul", "dl", "p"]):
        text = clean_text(node.get_text(" ", strip=True))
        if not text:
            continue

        if any(keyword in text for keyword in ["참고사이트", "문의사항", "작성"]):
            candidates.append(node)

    return candidates


#  본문 HTML을 본문/참고사이트/문의사항/작성 영역으로 나눕니다.
def split_body_and_footer(content_html: str) -> Dict[str, str]:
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


#  본문 끝에 남는 불필요한 안내 문구를 제거합니다.
def remove_trailing_noise_html(content_html: str) -> str:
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


#  본문 추출 실패 시 텍스트 줄 단위로 간단한 HTML을 다시 만듭니다.
def build_fallback_html_from_lines(soup: BeautifulSoup, title: str, date: str) -> str:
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
            html_parts.append(
                '<h2 class="kisa-section">{0}</h2>'.format(escape_html(line))
            )
        elif re.match(r"^[oO]\s+", line):
            html_parts.append('<p class="bullet">{0}</p>'.format(escape_html(line)))
        elif re.match(r"^[\-•①②③④⑤⑥⑦]", line):
            html_parts.append('<p class="sub-bullet">{0}</p>'.format(escape_html(line)))
        else:
            html_parts.append("<p>{0}</p>".format(escape_html(line)))

    return "\n".join(html_parts)


#  본문 영역을 복사한 뒤 링크, 표, 이미지 스타일을 정리합니다.
def prepare_main_body_html(main_body: Tag) -> str:
    body_clone = get_soup(str(main_body)).find()
    if body_clone is None:
        return ""

    absolutize_links(body_clone)
    normalize_tables(body_clone)
    inline_images_as_data_uri(body_clone)
    cleanup_image_wrappers(body_clone)
    normalize_img_attrs(body_clone)

    return str(body_clone)


#  추출된 본문이 너무 빈약하면 fallback 처리 대상으로 판단합니다.
def should_use_fallback(content_html: str) -> bool:
    body_length = get_text_length_from_html(content_html)
    has_images = has_img_in_html(content_html)
    has_tables = has_table_in_html(content_html)
    return body_length < 50 and not has_images and not has_tables


#  상세 페이지 HTML에서 제목, 날짜, 본문, 부가정보를 모두 추출합니다.
def extract_post_detail(detail_html: str, source_url: str, post_no: int) -> PostDetail:
    soup = get_soup(detail_html)

    board = soup.select_one("div.board")
    if board is None:
        board = soup

    board_parsed = get_soup(str(board))
    board_root = board_parsed.find() or board_parsed

    remove_layout_noise(board_root)

    title = extract_title_from_board(board_root)
    date = extract_date_from_board(board_root)

    main_body = pick_main_body(board_root)
    content_html = ""

    if main_body is not None:
        content_html = prepare_main_body_html(main_body)

    if should_use_fallback(content_html):
        content_html = build_fallback_html_from_lines(soup, title, date)

    content_html = remove_trailing_noise_html(content_html)

    split_result = split_body_and_footer(content_html)

    references_html = split_result["references_html"]
    contact_html = split_result["contact_html"]
    author_html = split_result["author_html"]

    # 본문 안에서 부가정보를 못 찾으면 하단 후보 영역을 따로 다시 살펴봅니다.
    if not (references_html or contact_html or author_html):
        footer_candidates = pick_footer_candidates(board_root)
        merged = "\n".join(str(node) for node in footer_candidates)

        if merged.strip():
            fallback_split = split_body_and_footer(merged)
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


#  추출된 본문이 실제로 사용할 만한지 검사합니다.
def is_valid_post_content(content_html: str) -> bool:
    body_length = get_text_length_from_html(content_html)
    return (
        body_length >= 20
        or has_img_in_html(content_html)
        or has_table_in_html(content_html)
    )


#  신규 게시물 목록을 순회하며 상세 정보를 수집합니다.
def collect_post_details(posts: List[PostSummary]) -> List[PostDetail]:
    results = []  # type: List[PostDetail]

    for post in posts:
        print("[INFO] 상세 수집: {0} - {1}".format(post.post_no, post.title))

        try:
            html = download_html(post.url)
            detail = extract_post_detail(html, post.url, post.post_no)

            if not is_valid_post_content(detail.content_html):
                print("[WARN] 본문 추출이 너무 짧아서 제외: {0}".format(post.post_no))
                continue

            # 상세 페이지에서 제목이나 날짜를 못 찾았을 때 목록 정보로 보완
            if not detail.title:
                detail.title = post.title
            if not detail.date:
                detail.date = post.date

            results.append(detail)

        except Exception as exc:
            print("[ERROR] 게시물 {0} 처리 실패: {1}".format(post.post_no, exc))

    return results


# HTML / PDF 생성 함수
#  게시물 하단의 참고사이트/문의사항/작성/원문 링크 블록을 만듭니다.
def build_post_footer_blocks(post: PostDetail) -> str:
    footer_blocks = []

    if has_meaningful_html(post.references_html):
        footer_blocks.append(
            """
            <section class="meta-block">
                <h3 class="meta-title">참고사이트</h3>
                <div class="meta-content">
                    {0}
                </div>
            </section>
            """.format(
                post.references_html
            )
        )

    if has_meaningful_html(post.contact_html):
        footer_blocks.append(
            """
            <section class="meta-block">
                <h3 class="meta-title">문의사항</h3>
                <div class="meta-content">
                    {0}
                </div>
            </section>
            """.format(
                post.contact_html
            )
        )

    if has_meaningful_html(post.author_html):
        footer_blocks.append(
            """
            <section class="meta-block">
                <h3 class="meta-title">작성</h3>
                <div class="meta-content">
                    {0}
                </div>
            </section>
            """.format(
                post.author_html
            )
        )

    footer_blocks.append(
        """
        <section class="meta-block origin-link-block">
            <h3 class="meta-title">원문 링크</h3>
            <div class="meta-content">
                <a href="{0}">{1}</a>
            </div>
        </section>
        """.format(
            post.url, escape_html(post.url)
        )
    )

    return "".join(footer_blocks)


#  게시물 목록을 고객사 전달용 HTML 보고서로 만듭니다.
def build_report_html(posts: List[PostDetail]) -> str:
    sections = []

    for index, post in enumerate(posts):
        section_class = "post-section first-post" if index == 0 else "post-section"
        footer_html = build_post_footer_blocks(post)

        sections.append(
            """
            <section class="{section_class}">
                <div class="notice-card">
                    <header class="notice-header">
                        <div class="notice-brand">KISA보안공지</div>
                        <div class="notice-title-row">
                            <h1 class="notice-title">{title}</h1>
                            <div class="notice-date">{date}</div>
                        </div>
                    </header>

                    <article class="notice-body">
                        {content_html}
                    </article>

                    <footer class="notice-footer">
                        {footer_html}
                    </footer>
                </div>
            </section>
            """.format(
                section_class=section_class,
                title=escape_html(post.title),
                date=escape_html(post.date or "-"),
                content_html=post.content_html,
                footer_html=footer_html,
            )
        )

    return """
<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="utf-8">
    <title>KISA 보안공지 신규 게시물 {post_count}건 보고서</title>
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
            <h1>KISA 보안공지 신규 게시물 {post_count}건 보고서</h1>
            <p class="cover-subtitle">
                KISA 보안공지 게시판의 신규 등록된 게시물의 결과 문서입니다.
            </p>
        </div>
    </section>

    {sections}
</body>
</html>
""".format(
        post_count=len(posts),
        sections="".join(sections),
    )


#  WeasyPrint 경고 출력을 잠시 숨깁니다.
@contextlib.contextmanager
def suppress_stderr():
    old_stderr = sys.stderr
    try:
        with open(os.devnull, "w", encoding="utf-8") as devnull:
            sys.stderr = devnull
            yield
    finally:
        sys.stderr = old_stderr


#  HTML 보고서를 파일로 저장하고 PDF로 변환합니다.
def build_report_pdf(posts: List[PostDetail], output_dir: Path) -> Path:
    ensure_dir(output_dir)

    now_str = datetime.now().strftime("%Y%m%d")
    pdf_path = output_dir / "KISA_BONO_{0}.pdf".format(now_str)
    html_path = output_dir / "KISA_BONO_{0}.html".format(now_str)

    html_string = build_report_html(posts)
    html_path.write_text(html_string, encoding="utf-8")

    with suppress_stderr():
        HTML(string=html_string, base_url=BASE_URL).write_pdf(str(pdf_path))

    return pdf_path


# 실행 함수
#  크롤링부터 PDF 생성까지 전체 작업을 순서대로 실행합니다.
def main() -> None:
    print("[INFO] KISA 보안공지 크롤링 시작")
    print("[INFO] 마지막 처리 게시물 번호(가정): {0}".format(LAST_PROCESSED_POST_NO))

    new_posts = get_new_posts(LAST_PROCESSED_POST_NO)

    if not new_posts:
        print("[INFO] 신규 게시물이 없습니다.")
        return

    print("[INFO] 신규 게시물 수: {0}".format(len(new_posts)))
    for post in new_posts:
        print("  - {0} | {1} | {2}".format(post.post_no, post.title, post.date))

    detailed_posts = collect_post_details(new_posts)

    if not detailed_posts:
        raise RuntimeError("본문 추출에 모두 실패했습니다.")

    pdf_path = build_report_pdf(detailed_posts, OUTPUT_DIR)
    print("[INFO] PDF 저장 완료: {0}".format(pdf_path))


if __name__ == "__main__":
    main()
