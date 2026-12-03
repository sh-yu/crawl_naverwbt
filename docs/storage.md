# 저장 폴더 DB

SQLite DB 두 종류는 `PRAGMA user_version = 1`을 사용합니다. 보관함을 옮길 때는 DB와 이미지 폴더를 함께 복사하세요. 앱에서 저장을 완료하거나 중지한 뒤 복사하면 DB 커밋과 파일 생성을 모두 반영할 수 있습니다.

```text
Webtoon/
  library.sqlite3
  작품명 (12345)/
    episodes.sqlite3
    001-JPG/
      part-001.jpg
      part-002.jpg
    001-ZIP/
      panels.zip
```

## 보관함의 library.sqlite3

`series`는 작품을 찾는 인덱스입니다. `id`는 네이버 작품 번호이며 `folder`는 보관함 기준 상대 폴더명입니다. `name`, `category`, `thumbnail`은 목록에 표시할 메타데이터입니다. `last_opened`는 유닉스 에포크 기준 나노초입니다.

## 작품 폴더의 episodes.sqlite3

| 테이블 | 주요 내용 |
| --- | --- |
| `series` | 작품 번호, 이름, 카테고리, 썸네일 URL. 이 DB만으로 작품을 식별할 수 있습니다. |
| `episodes` | 네이버 회차 번호 `number`, 이름, 등록일 문자열, 잠금 상태, 목록 포함 여부 `listed`, 썸네일 URL. |
| `exports` | 실제 파일이 생성된 회차와 형식. 키는 `(number, format)`이며 형식은 `jpg` 또는 `zip`입니다. |
| `files` | 작품 폴더 기준 상대 경로 `path`, 읽기 순서 `position`(1부터 시작), 바이트 수 `byte_size`. |
| `queue` | 저장 대기 중이거나 실패한 회차와 형식. `error`에 최근 실패 메시지가 남습니다. |
| `reading_progress` | 회차별 세로 스크롤 시작점 `fraction`(0~1). 아직 읽지 않은 회차는 행이 생기지 않습니다. |
| `reader_history` | 2.1.1부터 추가되는 선택적 테이블입니다. `position=1` 행에 마지막으로 연 회차 번호 `number`와 유닉스 에포크 기준 나노초 `opened_at`을 기록합니다. |

모바일 뷰어는 `exports`가 있는 회차를 번호순으로 표시하고, 선택한 형식의 `files`를 `position` 순으로 읽으면 됩니다. 회차가 공개 목록에서 사라져 `listed=0`인 경우에도 저장된 파일은 읽을 수 있습니다.

```sql
SELECT e.number, e.name, f.format, f.position, f.path
FROM files AS f
JOIN episodes AS e ON e.number = f.number
WHERE f.number = ? AND f.format = ?
ORDER BY f.position;
```

경로 구분자는 `/`입니다. 이동한 보관함이나 외부에서 받은 DB를 읽는 앱은 정규화한 경로가 해당 작품 폴더 내부인지 확인해야 합니다. JPG는 각 파일을 순서대로 붙여 표시합니다. ZIP은 파일명 앞의 숫자 순서대로 원본 패널을 표시합니다. ZIP 엔트리는 압축을 풀어 파일 시스템에 쓰지 않고 스트림으로 읽을 수 있습니다.

다운로드 앱은 완성한 파일을 먼저 게시하고 해당 회차의 DB와 대기열을 한 트랜잭션에서 갱신합니다. 그 사이에 앱이 종료되어도 해당 작품을 다시 조회하면 완성된 폴더를 재등록하고 대기열에서 제거합니다. 이 과정에서 기존 2.0.0의 `NNN-JPG`·`NNN-ZIP` 폴더도 가져옵니다.

**DB 동기화**는 보관함 아래의 작품별 DB와 기존 내보내기 폴더를 확인합니다. 이미지 파일을 남겨 둔 채 보관함 인덱스를 다시 만들고, 파일 목록과 저장 상태를 실제 폴더에 맞춥니다. 작품별 DB가 없는 구형 폴더에서 가져온 회차는 작품을 조회해 제목을 채울 때까지 번호로 표시됩니다.

**JPG를 ZIP으로 정리 후 원본 삭제**로 만든 ZIP에는 저장된 JPG 조각이 `0001.jpg`, `0002.jpg` 순으로 들어갑니다. ZIP을 검증해 기존 JPG와 동일할 때에만 원본 JPG 파일과 해당 DB 항목을 제거합니다. 새 ZIP은 원본 패널 ZIP과 같은 `exports` 및 `files` 인덱스를 사용합니다. 일치하지 않는 기존 ZIP과 JPG는 모두 보존합니다. **DB 불러오기**는 선택한 DB의 보관함을 열며, 상대 경로로 연결된 이미지 폴더를 함께 읽습니다.
