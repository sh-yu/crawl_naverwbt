# 웹툰 저장소 2.0

네이버 정식 웹툰, 베스트도전, 도전만화의 공개 회차를 로컬 폴더에 저장합니다. 작품 목록이나 회차 주소를 붙여넣으면 한국어 화면에서 회차를 고르고 진행 상황을 확인할 수 있습니다.

## 설치 및 실행

Python 3.11 이상이 필요합니다. 저장소 폴더에서 실행하세요.

```sh
python -m pip install .
python -m naverwbt
```

브라우저가 열리면 작품 주소나 `titleId`를 입력하세요. PC·모바일 주소와 기존 `.nhn` 주소도 사용할 수 있습니다. 회차 주소를 입력하면 주소의 `no`가 저장 대상으로 선택됩니다. 현재 페이지 전체를 선택하거나 번호 범위를 지정할 수 있고, 한 번에 최대 50개를 저장합니다. 화면을 닫기 전에 저장 결과를 확인하세요.

| 형식 | 저장 결과 |
| --- | --- |
| 세로 JPG | 패널을 세로로 이어 붙입니다. 긴 회차는 `part-001.jpg`, `part-002.jpg` 순으로 나눕니다. |
| 원본 ZIP | 원본 이미지 파일을 패널 순서대로 `panels.zip`에 넣습니다. |

기본 위치는 실행 폴더의 `downloads`입니다. 작품과 회차·파일 형식별로 폴더를 만들며, 같은 형식으로 이미 저장한 회차는 건너뜁니다. 다른 위치를 쓰려면 `--output`을 지정하세요. 화면의 저장 위치와 회차별 결과에 경로가 표시됩니다.

```sh
python -m naverwbt --output "./my-webtoons"
```

## 명령줄

```sh
python -m naverwbt --source 651673 --from 1 --to 3 --format zip
python -m naverwbt --source "https://m.comic.naver.com/bestChallenge/detail?titleId=810260&no=1"
```

`--no-browser`를 쓰면 작업실 주소만 출력합니다. `--port`로 로컬 포트를 고를 수 있습니다. 기존 `crawl_NaverWebToon.py`와 `crawl_NaverBestChall.py`의 대화형 실행도 지원합니다.

## 호환 범위

2026년 12월 3일 기준으로 네이버의 작품 정보, 페이지별 회차 목록, 공개 회차 뷰어를 확인했습니다. 네이버가 화면이나 응답 형식을 바꾸면 업데이트가 필요할 수 있습니다. 저장 권한이 있는 공개 회차에 사용해 주세요. 로그인·쿠키 결제·이용권이 필요한 회차는 네이버에서 열어 볼 수 있습니다.

```sh
python -m unittest discover -s tests -v
```
