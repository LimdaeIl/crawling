from pathlib import Path
from typing import Any, Dict, List

from config import Config
from crawler import KisaCrawler, PostDetail
from logger import log_info
from report_builder import build_email_summary_html, write_report_files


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
            "email_summary_html": "",
            "posts": [],
        }

    html_path, pdf_path = write_report_files(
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
        "pdf_path": str(pdf_path) if write_pdf else "",
        "email_summary_html": email_summary_html,
        "posts": build_result_posts(detailed_posts),
    }
