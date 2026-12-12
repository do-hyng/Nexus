# README 작성 및 유지 규칙

이 문서는 `README.md`의 필수 구조, 사실성 기준, 관리 명령 표 동기화 방식, PR별 수정 기준을 정의합니다. 재사용 가능한 초안 골격은 [README_TEMPLATE.md](README_TEMPLATE.md)를 참고합니다.

## 1. 필수 포함 항목

`README.md`는 한국어로 작성하며 아래 항목을 명확히 다뤄야 합니다.

1. **목적과 실제 현재 상태:** 프로젝트 목적, 현재 동작하는 범위, 아직 미완료·미측정인 범위.
2. **단일 터미널 및 역할·모델 분담:** 하나의 가시 Codex 터미널 구조와 Codex / Claude / Gemini의 역할·모델·금지 경계.
3. **사전 준비와 설치·설정** 최소 Python 버전(`3.10+`), Git, 인증된 공급자 CLI, 사용자 쓰기 가능한 경로의 Windows CMD 기준 복제·드라이런·적용(`-LauncherDir`)·업데이트·제거 명령.
4. **사용 방법과 설정 기본값:** Codex 내 `$nexus` 호출, 핵심 CLI 흐름, JSON 설정 파일(`config.example.json`)과 고정 모델·폴백 차단 정책.
5. **관리 CLI 명령 표:** `<!-- nexus:cli:start -->` ~ `<!-- nexus:cli:end -->` 마커로 구분된 자동 생성 표.
6. **개발·검증 명령과 검증 구분:** 오프라인/모의 테스트(`pytest`), 메타데이터 `preflight`, 소규모 라이브 스모크, 미완료 실측 A/B/C 벤치마크의 구분.
7. **설치 파일·상태 경로 및 복구·한계** OS 샌드박스 비보장, 서버 캐시·구독 할당량 절감 비보장, `OUTCOME_UNKNOWN` 수동 정산, 공개 배포본 이용 허락(`LICENSE.md`) 안내.
8. **관련 문서 링크:** 작업 규칙, 아키텍처, 개발·문제 해결 가이드, 성능 검토 보고서(`PERFORMANCE_REVIEW.md`)와 단기 개선 우선순위.

## 2. 현재 상태와 계획 구분 및 증거 규칙

- **미실행·미검증 항목을 완료로 표기 금지:** CI 통과, 브랜치 보호 활성화, 전역 설치 확인, 라이브 A/B/C 벤치마크 성공 등을 실제 실행 근거 없이 완료로 적지 않습니다.
- **테스트 통과 수치 임의 작성 금지:** README에 고정된 통과 개수를 지어내지 않고, 검증 명령과 PR 검증 기록에서 실제 수치를 확인하도록 안내합니다.
- **검증 성격 구분:**
  - 오프라인/모의 단위·통합 테스트(`python -m pytest tests`)
  - 추론 호출 없는 메타데이터 검증(`nexus preflight --provider all`)
  - 소규모 라이브 스모크(연결·세션 연속성 확인용, 성능·절감 벤치마크 아님)
  - 실제 Claude A/B/C 벤치마크(완료 전까지 미측정으로 명시)
- **비보장 원칙:** 서버 측 프롬프트 캐시 적중률이나 캐시 읽기 토큰 수를 구독 할당량 절감률로 환산하거나 보장하지 않습니다.
- **개인정보·비밀정보 금지:** 계정 이메일, 개인 홈 절대 경로(`%USERPROFILE%` 대신 실제 사용자명 포함 경로), 원본 세션 ID·PID, `.runtime/` 로그, API 키·토큰을 문서에 포함하지 않습니다.

## 3. 관리 명령 표 동기화 (`scripts/sync_readme.py`)

- `README.md`의 CLI 명령 표는 `<!-- nexus:cli:start -->`와 `<!-- nexus:cli:end -->` 사이에 위치합니다.
- `scripts/sync_readme.py`는 `autodispatch.cli.build_parser()`를 메모리에서 읽어 표를 생성합니다. 상태 디렉터리를 생성하거나 공급자 CLI를 호출하지 않으며, 마커 바깥의 사람이 작성한 설명은 한 글자도 건드리지 않습니다.
- 갱신 및 검증 명령:

```cmd
python scripts/sync_readme.py
python scripts/sync_readme.py --check
```

- `scripts/setup.ps1 -Apply` 실행 시 로컬에서 관리 명령 표를 자동으로 갱신합니다.
- GitHub Actions CI는 읽기 전용 토큰으로 `python scripts/sync_readme.py --check`를 실행해 드리프트만 검출하며, PR 브랜치에 자동 커밋/푸시하지 않습니다. CI가 실패하면 로컬에서 `python scripts/sync_readme.py`를 실행해 커밋합니다.

## 4. PR에서 README를 수정해야 하는 경우

**수정이 필요한 경우:**

- 새로운 CLI 명령, 옵션, 역할 라우팅 정책, 모델 프로파일이 추가·변경된 경우
- 설치·제거 절차, `scripts/setup.ps1`, 상태 경로, `config.example.json` 스키마, 최소 Python 버전이 바뀐 경우
- 테스트·검증 명령이나 저장소 운영 규칙, 검증 상태(예: 라이브 벤치마크 완료)가 달라진 경우

**수정하지 않아도 되는 경우:**

- 사용자 흐름·CLI·설정·설치·검증 명령에 영향이 없는 내부 리팩터링, 버그 수정, 단위 테스트 보강. 이 경우 PR의 `README 확인` 항목에 변경 불필요 사유를 한 줄로 적습니다.

## 5. 템플릿 및 역사 원문 예외

- `docs/README_TEMPLATE.md`의 자리표시자(`<프로젝트명>` 등)와 `inputs/design-v2.md`의 역사적 설계 원문은 의도된 보존 대상이므로 저장소 검사기(`scripts/check_repository.py`)가 오류로 거부하지 않습니다.
