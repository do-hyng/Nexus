# Inventory Reservation 동결 벤치마크

Nexus와 단독 기준선을 동일 조건으로 비교·검증하기 위한 동결(frozen) 벤치마크 디렉터리입니다.

## 파일 구성

- `BENCHMARK_REQUEST.md`: 솔버에 전달하는 공개 작업 요청서 (`SHA-256: dff7e543d1ab21c41d630a825fbb5de79c0dea5c410b07da146c0e77c832eb3a`).
- `evaluate.py`, `invres_cases.py`, `invres_harness.py`: Claude가 별도 작성하고 동결·독립 승인한 외부 채점기 및 **54개 테스트** 오라클.

## 공정 실행 및 재현 규칙

- 솔버에는 `BENCHMARK_REQUEST.md`와 깨끗한 대상 작업 디렉터리만 제공합니다. 오라클 파일, 비공개 실행 추적 로그, 숨겨진 요구사항은 절대 솔버에 전달하지 않습니다.
- 대상 작업 디렉터리와 채점 결과 출력 파일은 이 벤치마크 디렉터리 및 저장소 바깥의 격리된 경로를 사용합니다.
- 채점기 인자 확인 및 실행:

```cmd
python benchmarks\inventory-reservation\evaluate.py --help
```

확인된 인자 형식에 맞춰 격리된 대상 작업 디렉터리와 저장소 외부 결과 경로를 지정해 실행합니다.

## 관련 기록

- [2026-12-09 쌍대 비교 보고서 (양측 54/54 완료)](../../docs/COMPARISON_2026-12-09.md)

이 완료 비교는 PR #4 감사 모드 기준이며, 이후 `delegate` 기본 경로의 성능으로 해석하지 않습니다.
