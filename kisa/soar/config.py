from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict


@dataclass
class Config:
    base_url: str = "https://www.boho.or.kr"
    list_url: str = "https://www.boho.or.kr/kr/bbs/list.do?menuNo=205020&bbsId=B0000133"
    timeout: int = 20
    max_retries: int = 3
    request_sleep_min: float = 0.15
    request_sleep_max: float = 0.35
    output_dir: Path = Path("/tmp")
    headers: Dict[str, str] = field(
        default_factory=lambda: {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/146.0.0.0 Safari/537.36"
            )
        }
    )
    verify_ssl: bool = True
    write_pdf: bool = True
