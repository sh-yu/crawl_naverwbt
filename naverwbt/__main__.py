import argparse
import sys
from pathlib import Path

from naverwbt import __version__
from naverwbt.account import NaverAccount
from naverwbt.export import FORMATS, episode_range
from naverwbt.library import Library
from naverwbt.naver import CrawlError, Naver, parse_source


def run_cli(source, first, last, output, format_name, category=None):
    title_id, episode = parse_source(source)
    first = first if first is not None else episode
    if first is None:
        raise CrawlError("작품 주소나 번호로 저장하려면 시작 회차(--from)를 지정해 주세요.")
    bounds = episode_range(first, last if last is not None else first)
    failed = False

    def report(event):
        nonlocal failed
        state = event["type"]
        number = event["number"]
        if state == "start":
            print(f'[{event["index"]}/{event["total"]}] {number}번 회차 확인 중', flush=True)
        elif state == "failed":
            failed = True
            print(f'{number}번 회차 저장 실패 — {event["message"]}', file=sys.stderr)
        elif state in {"saved", "exists"}:
            label = "저장 완료" if state == "saved" else "이미 저장됨"
            print(f'{label} · {event["path"]}', flush=True)

    with NaverAccount().session() as session:
        naver = Naver(session)
        title = naver.title(title_id)
        if category and title["category"] != category:
            raise CrawlError("작품 번호와 스크립트의 연재 구분이 일치하지 않습니다.")
        catalog = naver.catalog(title)
        numbers = [row["no"] for row in catalog if not row["locked"] and row["no"] in bounds]
        if not numbers:
            raise CrawlError("지정한 번호 범위에 저장할 공개 회차가 없습니다.")
        library = Library(output)
        with library.open(library.store(title, catalog)) as series:
            series.save(naver, title, numbers, format_name, report)
    return int(failed)


def legacy_cli(category):
    try:
        source = input("작품번호: ")
        first = input("시작할 화: ")
        last = input("완료할 화: ")
        return run_cli(source, first, last, Path.cwd() / "downloads", "jpg", category)
    except (CrawlError, EOFError) as exc:
        print(str(exc) or "입력이 종료되었습니다.", file=sys.stderr)
        return 1


def main():
    from naverwbt.updater import INSTALL, installer_entry

    if len(sys.argv) == 4 and sys.argv[1] == INSTALL:
        return installer_entry(*sys.argv[2:])
    parser = argparse.ArgumentParser(description="네이버 웹툰 저장소")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--output", type=Path, help="회차 저장 폴더")
    parser.add_argument("--source", help="화면 없이 저장할 작품 번호 또는 네이버 주소")
    parser.add_argument("--from", dest="first", help="시작 회차 번호")
    parser.add_argument("--to", dest="last", help="끝 회차 번호")
    parser.add_argument("--format", choices=sorted(FORMATS), default="jpg", help="명령줄 저장 형식")
    args = parser.parse_args()
    try:
        output = args.output.expanduser().resolve() if args.output else None
        if args.source is not None:
            return run_cli(args.source, args.first, args.last, output or Path.cwd() / "downloads", args.format)
        if args.first is not None or args.last is not None:
            parser.error("--from 및 --to는 --source와 함께 사용해 주세요.")
        from naverwbt.desktop import run

        run(output)
    except (CrawlError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
