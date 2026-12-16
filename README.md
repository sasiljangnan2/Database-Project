# 기차 예약 및 승차권 관리 시스템

데이터베이스설계 7분반 2팀. Python · FastAPI · Jinja2 · Bootstrap · MySQL.

## 현재 제공 범위

제공된 제안서·업무분석서와 후속 첨부 ERD를 바탕으로 구성한 **팀 개발 시작용 프로젝트**다.
서버 프레임워크는 **FastAPI**로 통일했다. 팀원은 먼저 [작업 시작 안내](docs/11-team-start.md)를 읽고 담당 파일에서 시작한다.

| 구분 | 제공 내용 |
| --- | --- |
| 실행 코드 | 회원·인증, 운행 검색, 예약·결제·발권, 환불·탑승, 관리자 운영 API와 ORM 16개 |
| 프론트 공통 | base.html, API 클라이언트, 11개 샘플 JSON, DB 없는 개발 미리보기 |
| DB 파일 | 첨부 ERD 기준 MySQL 16개 테이블 DDL, seed, 기존 DB 변경안, Docker Compose |
| 컨테이너·배포 | 웹 Dockerfile, 웹+DB Compose 실행, Render Docker 배포 안내 |
| 개발 문서 | 요구사항, 설계서·ERD, API 계약, 업무·개발 규칙, 테스트 계획, 역할·작업 순서 |
| 협업 파일 | pull·push·PR 규칙, PR·이슈 템플릿, GitHub Actions CI, Git 제외 규칙 |

회원가입·로그인·로그아웃·본인 조회·정보 수정·비밀번호 변경은 구현했다.
회원은 여러 좌석을 한 번에 예약하고 시연 결제로 개별 승차권을 발권할 수 있다. 관리자는 탑승 확인·환불·운행 취소를 처리한다.

시연은 `/docs`에서 로그인한 뒤 출발 전 운행으로 진행한다. 기본 seed의 운행일은 2026-12-01이므로 이후에는 관리자 API에서 미래 운행과 정차 일정을 먼저 등록한다. 예약과 결제에 필요한 ID 및 요청 예시는 [API 명세](docs/04-api.md)에서 확인할 수 있다.

## 시작

팀 공통 권장 환경은 Python 3.12이며 프로젝트는 3.11 이상을 대상으로 한다. PowerShell에서 아래 명령을 실행한다.
홈·상태 확인·프론트 샘플 미리보기는 DB 없이 실행할 수 있다. 회원 API는 초기화한 MySQL과 JWT 비밀키가 필요하다.

~~~powershell
# 각자 저장소를 clone한 프로젝트 루트에서 실행
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c constraints.txt -e ".[dev]"
.\.venv\Scripts\python.exe scripts/setup_local.py
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
~~~

로컬 주소: http://127.0.0.1:8000, 실행 중인 API 문서: http://127.0.0.1:8000/docs.
홈 화면은 Bootstrap CDN을 사용하므로 해당 스타일에는 인터넷 연결이 필요하다.
전체 API 계약은 docs/openapi.json을 Swagger Editor 등에 불러와 확인한다.
앱의 /docs에는 실제 구현된 API만 표시된다.

Python 3.12 실행 경로를 직접 사용해도 된다. `setup_local.py`가 개인 비밀키와 개발 미리보기 설정을 생성한다.
미리보기 주소는 `/dev/preview`이며 실제 예약·결제를 처리하지 않는다.
환경파일이 이미 있으면 setup_local.py가 보존하므로 JWT_SECRET_KEY를 직접 확인한다. 서버 종료는 Ctrl+C다.

## 개발 DB 실행

Docker Desktop의 Compose를 사용한다. 별도 터미널에서 프로젝트 루트로 이동해 실행한다.
직접 설치한 MySQL을 사용한다면 8.0.16 이상에서 SQL을 순서대로 적용하고 `.env`를 맞춘다.

~~~powershell
docker compose up -d db
docker compose ps
~~~

DB는 첫 볼륨 생성 시 db/001_schema.sql, db/002_seed.sql을 순서대로 적용한다.
기존 볼륨에서는 초기 SQL이 다시 실행되지 않는다. 데이터를 지우는 down -v 대신
변경 SQL을 새 마이그레이션으로 작성해 검토 후 적용한다.
기존 14개 테이블 DB를 만들었다면 [마이그레이션 안내](db/migrations/README.md)를 읽는다.
신규 DB에는 `db/migrations/003_reference_erd.sql`을 적용하지 않는다.
DB 직접 연결: localhost:3307 / train_app / train_app / train_local_pw.
이는 로컬 개발 전용 값이며 외부 배포 시 별도 계정과 비밀값을 사용한다.

## Docker로 웹 실행

Docker Desktop을 실행한 뒤 프로젝트 루트에서 실행한다.

```powershell
py -3.12 scripts/setup_local.py
docker compose --profile web up --build -d
```

홈페이지는 http://127.0.0.1:8000/, API 문서는 http://127.0.0.1:8000/docs다.
웹 컨테이너는 Compose의 MySQL에 연결하며 로컬 `.env`의 인증 설정을 사용한다.
Render에서 Language를 Docker로 선택하는 방법과 환경변수는 [배포 안내](docs/12-deployment.md)를 따른다.

## 검증

~~~powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m openapi_spec_validator docs/openapi.json
~~~

회원·인증·계약·ORM·미리보기 단위 테스트를 제공한다. MySQL 제약·ORM 검사 5개는 TEST_DATABASE_URL이 없으면 건너뛴다.
프론트 클라이언트 검사는 Node.js 22 이상에서 `node --test tests/frontend.test.mjs`로 실행한다.
빈 전용 DB에서 실행하는 방법과 검증 범위는 [테스트 계획](docs/08-test-plan.md)을 따른다.
CI는 MySQL 8.4 서비스에서 DB 검사를 실행하고 Docker 이미지 빌드·사용자 지정 포트·HTML·API 문서·정적 파일 응답도 확인한다.

## 문서

| 파일 | 내용 |
| --- | --- |
| [docs/설계서.md](docs/설계서.md) | FastAPI 기준 기술 스택, 시스템 구성·주요 처리 설계 |
| [docs/11-team-start.md](docs/11-team-start.md) | 팀원별 담당 파일·첫 작업, 공통 인증·프론트 샘플 사용법 |
| [docs/12-deployment.md](docs/12-deployment.md) | Docker 실행, Render Docker 설정, 환경변수·DB 준비 |
| [docs/01-requirements.md](docs/01-requirements.md) | 범위, 요구사항, 팀원 역할 |
| [docs/02-architecture.md](docs/02-architecture.md) | 폴더 구조, FastAPI 개발 방식 |
| [docs/03-database.md](docs/03-database.md) | 16개 테이블, 열차종류 FK, 구간별 좌석점유 PK, 잠금 처리 |
| [docs/ERD.mmd](docs/ERD.mmd) | 16개 테이블 관계를 나타낸 Mermaid ERD |
| [docs/04-api.md](docs/04-api.md) | 요청·응답·권한·오류 계약 |
| [docs/openapi.json](docs/openapi.json) | 전체 예정 API OpenAPI 3.1 계약 |
| [docs/05-business-rules.md](docs/05-business-rules.md) | 구간 중복, 상태 전이, 결제·환불 |
| [docs/06-development.md](docs/06-development.md) | 코딩, DB 변경, 보안 규칙 |
| [docs/07-git-workflow.md](docs/07-git-workflow.md) | branch, commit, pull, push, PR |
| [docs/08-test-plan.md](docs/08-test-plan.md) | 기능·권한·동시성 검증 |
| [docs/09-roadmap.md](docs/09-roadmap.md) | 작업 순서 및 완료 기준 |
| [docs/10-decisions.md](docs/10-decisions.md) | 출처, 원문과 추가 설계의 구분 |
| [docs/sources/README.md](docs/sources/README.md) | 제공된 두 문서의 링크와 텍스트 사본 안내 |
| [docs/sources/ERD-reference.png](docs/sources/ERD-reference.png) | 사용자 첨부 DB 설계 기준 이미지 |
| [db/migrations/README.md](db/migrations/README.md) | 기존 14개 테이블 DB 변경 전 점검·적용·복구 안내 |
| [docs/verification.json](docs/verification.json) | 이번 파일 구성·실행 검증 결과와 미검증 항목 |

## 팀 작업 시작

1. `docs/11-team-start.md`에서 공통 실행 방법과 담당 파일·첫 작업을 확인한다.
2. `docs/04-api.md`와 `docs/openapi.json`으로 요청·응답을 맞춘다.
3. `docs/06-development.md`와 `docs/07-git-workflow.md`에 따라 기능 브랜치에서 작업한다.
4. 테스트 후 PR 템플릿에 변경 내용·결과·DB 적용 순서를 작성한다. CI 통과와 최신 대상 브랜치 반영 후 작성자가 병합할 수 있다.

이슈 작성·연결과 리뷰 요청·승인은 선택 사항이다.

GitHub의 branch protection은 문서만으로 적용되지 않는다.
저장소 관리자가 docs/07-git-workflow.md에 따라 설정해야 한다.
이 프로젝트는 원격 저장소 연결·commit·push를 자동 수행하지 않는다.

