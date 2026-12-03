# 웹툰 저장소 2.2.0

네이버 정식 웹툰·베스트도전·도전만화의 공개 회차를 Windows에서 저장합니다. 저장 권한이 있는 회차에 사용하세요.

## Windows에서 실행

`WebtoonArchive.exe`를 실행합니다. EXE에 Python과 필요한 라이브러리가 포함되어 있습니다.

1. 작품 목록이나 회차 주소, 또는 작품 번호를 입력하고 **조회**를 누릅니다. PC·모바일 주소와 기존 `.nhn` 주소를 지원합니다.
2. 회차를 개별 선택하거나 **전체 선택**을 누릅니다. **번호 범위**를 선택하면 입력한 시작·끝 번호를 포함해 구간 전체를 저장할 수 있습니다. 목록에 없거나 접근이 제한된 번호는 건너뜁니다.
3. 형식을 고르고 **저장**을 누릅니다. 기본 저장 위치는 사용자 폴더 아래의 `Downloads\Webtoon`이며, **저장 → 저장 폴더 변경**에서 바꿀 수 있습니다.
4. 저장 도중에는 **저장 → 작업 중지**를 사용할 수 있습니다. 같은 작품과 형식에서 **저장 → 이어 저장**을 선택하면 남은 회차와 실패한 회차를 다시 시도합니다.

**보관함**에서 저장된 작품명과 작품 번호를 확인하고, 회차 제목을 선택해 열 수 있습니다. 최근에 본 작품이 먼저 선택되고, 작품마다 마지막으로 본 회차 번호를 기억합니다. 기존 회차 목록에서 저장한 회차를 더블클릭해 바로 열 수도 있습니다.

뷰어의 **너비 맞춤**, **− / +**, 배율 선택 또는 **Ctrl+휠**로 크기를 조절합니다. 이미지 위에서 휠을 누르고 마우스를 위아래로 움직이면 자동 스크롤됩니다. 휠을 다시 누르거나 Esc를 누르면 멈춥니다.

| 형식 | 저장 결과 |
| --- | --- |
| JPG | 패널을 세로로 이어 붙입니다. 긴 회차는 `part-001.jpg`부터 순서대로 나눕니다. |
| ZIP | 원본 패널 파일을 순서대로 `panels.zip`에 넣습니다. |

이미 같은 형식으로 저장된 회차는 건너뜁니다. 로그인이나 이용권이 필요한 회차는 접근 제한으로 표시됩니다.

## 보관함 관리

- **DB 불러오기**에서 `library.sqlite3` 또는 작품 폴더의 `episodes.sqlite3`를 선택합니다. 앱은 DB가 있는 보관함을 열고 함께 저장된 이미지를 사용합니다.
- **DB 동기화**로 현재 보관함의 파일과 작품 DB를 다시 읽습니다. 회차 제목이 없는 기존 파일은 번호로 표시되며, 작품을 조회하면 제목을 가져옵니다.
- **기존 JPG를 ZIP으로 정리**는 회차별 JPG 조각을 순서대로 묶어 ZIP을 만들고 작품 DB에 등록합니다. 기존 JPG와 이미 있는 ZIP을 보존합니다.

모바일 뷰어의 연동 방식은 [저장 폴더 DB](docs/storage.md)에 있습니다.

## 업데이트

Windows EXE에서 **도움말 → 업데이트 확인**을 선택하세요. GitHub에 새 정식 버전이 있으면 확인 후 다운로드하고, 파일 크기와 SHA-256을 검증한 뒤 실행 파일을 교체하고 다시 시작합니다. **도움말 → GitHub 버전 내역**에서 이전 릴리스도 볼 수 있습니다.

## 소스에서 실행 및 빌드

Windows용 Python 3.11 이상에서 저장소 폴더를 열고 실행합니다.

```powershell
python -m pip install ".[build]"
python -m naverwbt
$icon = (Resolve-Path .\naverwbt\app.ico).Path
python -m PyInstaller --onefile --windowed --noupx --name WebtoonArchive --paths . --exclude-module numpy --specpath build --version-file (Resolve-Path .\windows-version.txt) --icon $icon --add-data "${icon}:naverwbt" naverwbt/__main__.py
```

빌드 결과는 `dist\WebtoonArchive.exe`에 생성됩니다.

## 명령줄

```powershell
python -m naverwbt --source 651673 --from 1 --to 3 --format zip --output ./downloads
python -m unittest discover -s tests -v
```

기존 대화형 스크립트 `crawl_NaverWebToon.py`와 `crawl_NaverBestChall.py`도 실행할 수 있습니다.
