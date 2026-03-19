import json

from runner import run_job


if __name__ == "__main__":
    result = run_job(
        last_processed_post_no=2380,
        output_dir=r"C:\github\crawling\kisa\temp",
        write_pdf=True,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))