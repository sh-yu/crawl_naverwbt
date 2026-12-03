# 웹툰 저장소 2.0.0

네이버 정식 웹툰·베스트도전·도전만화의 공개 회차를 Windows에서 저장합니다. 저장 권한이 있는 회차에 사용하세요.

## Windows에서 실행

`WebtoonArchive.exe`를 실행합니다. EXE에 Python과 필요한 라이브러리가 포함되어 있습니다.

1. 작품 목록이나 회차 주소, 또는 작품 번호를 입력하고 **조회**를 누릅니다. PC·모바일 주소와 기존 `.nhn` 주소를 지원합니다.
2. 회차의 선택 칸을 누르거나 **번호 범위**를 지정합니다. 회차 선택은 페이지를 이동해도 유지되며, 한 번에 최대 50개를 저장합니다.
3. 형식을 고르고 **저장**을 누릅니다. 기본 저장 위치는 사용자 폴더 아래의 `Downloads\Webtoon`입니다.

| 형식 | 저장 결과 |
| --- | --- |
| JPG | 패널을 세로로 이어 붙입니다. 긴 회차는 `part-001.jpg`부터 순서대로 나눕니다. |
| ZIP | 원본 패널 파일을 순서대로 `panels.zip`에 넣습니다. |

이미 같은 형식으로 저장된 회차는 건너뜁니다. 로그인이나 이용권이 필요한 회차는 접근 제한으로 표시됩니다.

## 소스에서 실행 및 빌드

Windows용 Python 3.11 이상에서 저장소 폴더를 열고 실행합니다.

```powershell
python -m pip install ".[build]"
python -m naverwbt
python -m PyInstaller --onefile --windowed --noupx --name WebtoonArchive --paths . --exclude-module numpy --specpath build --version-file (Resolve-Path .\windows-version.txt) naverwbt/__main__.py
```

빌드 결과는 `dist\WebtoonArchive.exe`에 생성됩니다.

## 명령줄

```powershell
python -m naverwbt --source 651673 --from 1 --to 3 --format zip --output ./downloads
python -m unittest discover -s tests -v
```

기존 대화형 스크립트 `crawl_NaverWebToon.py`와 `crawl_NaverBestChall.py`도 실행할 수 있습니다.
