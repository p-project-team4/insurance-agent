# 보험 테이블 10개 ERD

작성: 데이터·쿼리 엔진 담당 · 2026-12-01 · **상태: 구현 완료, 팀 공통 기준**

전처리한 뒤의 테이블 구조를 설명한다. 컬럼 정의는 `agent/src/nl2sql_core/data/schema.py`, 실제 테이블 정의는 `agent/sql/001_insurance_tables.sql`에 있다. 값을 바꾼 방법은 [전처리 설명](preprocessing.md)을 참고한다.

실제 테이블 이름은 모두 `sdb1_i_`로 시작하고 소문자로 쓴다. 예를 들어 `CT_CONT`의 실제 이름은 `sdb1_i_ct_cont`다. 이 문서에는 실제 데이터의 값, 건수, 기간을 적지 않는다.

## 관계도

그림에는 테이블을 연결하는 주요 컬럼과 지급금액만 표시했다. 전체 컬럼은 [아래 표](#테이블별-전체-컬럼)에 있다.

```mermaid
erDiagram
    CT_RLPS }o..o{ CT_CONT : "증권번호"
    CT_RLPS }o..o{ CT_MGG : "증권번호"
    CT_CONT ||--o{ CT_CONT_VALID : "row_id (FK)"
    CT_MGG ||--o{ CT_MGG_VALID : "row_id (FK)"
    CT_RLPS }o..o{ PT_ACCD : "차주번호 + 차주구분"
    PT_ACCD |o..o{ PT_CONT : "사고번호 + 청구번호"
    PT_ACCD |o..o{ PT_VCTM : "사고번호 + 청구번호"
    PT_ACCD |o..o{ PT_PMNT : "사고번호 + 청구번호"
    PT_ACCD |o..o{ PT_PMNTDTL : "사고번호 + 청구번호"
    PT_VCTM |o..o{ PT_PMNT : "사고번호 + 청구번호 + 피해자물번호"
    PT_PMNT }o..o{ PT_PMNTDTL : "공통 컬럼 7개 (금액 중복 주의)"
    CT_RLPS["CT_RLPS (보험계약관계자정보)"] {
        BIGINT row_id PK "원본 행 순서"
        BIGINT join_sn "차주일련번호"
        VARCHAR(1) join_sn_typ "차주구분"
        BIGINT pol_sn "증권번호"
    }
    CT_CONT["CT_CONT (보험계약정보)"] {
        BIGINT row_id PK "원본 행 순서"
        BIGINT pol_sn "증권번호"
    }
    CT_CONT_VALID["CT_CONT_VALID (보험계약 유효기간)"] {
        BIGINT row_id PK, FK "부모 행의 row_id"
        VARCHAR(6) valid_start_ym PK "유효기간 시작월"
        VARCHAR(6) valid_end_ym "유효기간 종료월"
    }
    CT_MGG["CT_MGG (보험담보정보)"] {
        BIGINT row_id PK "원본 행 순서"
        BIGINT join_sn "차주일련번호"
        VARCHAR(1) join_sn_typ "차주구분"
        BIGINT pol_sn "증권번호"
    }
    CT_MGG_VALID["CT_MGG_VALID (보험담보 유효기간)"] {
        BIGINT row_id PK, FK "부모 행의 row_id"
        VARCHAR(6) valid_start_ym PK "유효기간 시작월"
        VARCHAR(6) valid_end_ym "유효기간 종료월"
    }
    PT_ACCD["PT_ACCD (청구사고정보)"] {
        BIGINT row_id PK "원본 행 순서"
        BIGINT join_sn "차주일련번호"
        VARCHAR(1) join_sn_typ "차주구분"
        BIGINT accd_sn "사고일련번호"
        BIGINT req_sn "청구일련번호"
    }
    PT_CONT["PT_CONT (청구계약정보)"] {
        BIGINT row_id PK "원본 행 순서"
        BIGINT accd_sn "사고일련번호"
        BIGINT req_sn "청구일련번호"
        BIGINT pol_sn "증권번호"
    }
    PT_PMNT["PT_PMNT (청구지급사유정보)"] {
        BIGINT row_id PK "원본 행 순서"
        BIGINT accd_sn "사고일련번호"
        BIGINT req_sn "청구일련번호"
        VARCHAR(2) sctr_cd "업권"
        BIGINT pol_sn "증권번호"
        BIGINT vctm_sn "피해자물일련번호"
        VARCHAR(5) pmnt_resn_cd "지급사유"
        VARCHAR(6) pmnt_dt "지급월"
    }
    PT_PMNTDTL["PT_PMNTDTL (청구지급상세사유정보)"] {
        BIGINT row_id PK "원본 행 순서"
        BIGINT accd_sn "사고일련번호"
        BIGINT req_sn "청구일련번호"
        VARCHAR(2) sctr_cd "업권"
        BIGINT pol_sn "증권번호"
        BIGINT vctm_sn "피해자물일련번호"
        VARCHAR(5) pmnt_resn_cd "지급사유"
        VARCHAR(6) pmnt_dt "지급월"
        BIGINT pmnt_amt "지급금액(천원)"
    }
    PT_VCTM["PT_VCTM (청구피해자물정보)"] {
        BIGINT row_id PK "원본 행 순서"
        BIGINT accd_sn "사고일련번호"
        BIGINT req_sn "청구일련번호"
        BIGINT vctm_sn "피해자물일련번호"
        BIGINT join_sn "차주일련번호"
        VARCHAR(1) join_sn_typ "차주구분"
    }
```

- **실선:** DB에 FK가 있다. 유효기간 테이블 2개만 해당한다.
- **점선:** 조회할 때 연결하는 방법이다. 연결되지 않는 행이 있을 수 있어 **DB에는 FK가 없다.**
- 한 행에 여러 행이 연결될 수 있으면 1:N, 양쪽 모두 여러 행이 연결될 수 있으면 N:M이다. 짝이 없는 행도 있을 수 있다.

## 테이블 한눈에 보기

| 구분 | 테이블 | 내용 |
|---|---|---|
| 계약 | `CT_RLPS` (보험계약관계자정보) | 계약자와 피보험자 |
| 계약 | `CT_CONT` (보험계약정보) | 보험 종류, 계약 상태, 계약 관련 월 |
| 계약 | `CT_CONT_VALID` (보험계약 유효기간) | 계약 행의 정보가 유효했던 기간 |
| 계약 | `CT_MGG` (보험담보정보) | 보장 항목과 금액 |
| 계약 | `CT_MGG_VALID` (보험담보 유효기간) | 담보 행의 정보가 유효했던 기간 |
| 사고·청구 | `PT_ACCD` (청구사고정보) | 피보험자, 사고월, 접수월 |
| 사고·청구 | `PT_CONT` (청구계약정보) | 청구와 관련된 보험계약 |
| 사고·청구 | `PT_PMNT` (청구지급사유정보) | 지급 사유, 심사 결과, 조사 여부 |
| 사고·청구 | `PT_PMNTDTL` (청구지급상세사유정보) | 상세 사유와 지급금액 |
| 사고·청구 | `PT_VCTM` (청구피해자물정보) | 피해자와 피해물 |

## 연결 방법

| 연결 | 사용하는 컬럼 | 관계 | FK |
|---|---|---|---|
| `CT_RLPS` ↔ `CT_CONT` | `pol_sn` | N:M | 없음 |
| `CT_RLPS` ↔ `CT_MGG` | `pol_sn` | N:M | 없음 |
| `CT_CONT` → `CT_CONT_VALID` | `row_id` | 1:N | 있음 |
| `CT_MGG` → `CT_MGG_VALID` | `row_id` | 1:N | 있음 |
| `CT_RLPS` ↔ `PT_ACCD` | `join_sn`, `join_sn_typ` | N:M | 없음 |
| `PT_ACCD` → `PT_CONT` | `accd_sn`, `req_sn` | 1:N | 없음 |
| `PT_ACCD` → `PT_VCTM` | `accd_sn`, `req_sn` | 1:N | 없음 |
| `PT_ACCD` → `PT_PMNT` | `accd_sn`, `req_sn` | 1:N | 없음 |
| `PT_ACCD` → `PT_PMNTDTL` | `accd_sn`, `req_sn` | 1:N | 없음 |
| `PT_VCTM` → `PT_PMNT` | `accd_sn`, `req_sn`, `vctm_sn` | 1:N | 없음 |
| `PT_PMNT` ↔ `PT_PMNTDTL` | `accd_sn`, `req_sn`, `sctr_cd`, `pol_sn`, `vctm_sn`, `pmnt_resn_cd`, `pmnt_dt` | N:M | 없음 |

## 조회할 때 주의할 점

- **금액 중복:** 전체 지급액은 `PT_PMNTDTL`에서만 더한다. `PT_PMNT`와 연결하면 공통 컬럼 7개를 모두 써도 같은 금액이 여러 번 더해질 수 있다.
- **행 수 증가:** `PT_CONT`, `PT_VCTM`, `PT_PMNT`, `PT_PMNTDTL`을 사고번호 + 청구번호만으로 서로 연결하면 행이 늘어날 수 있다.
- **개인 연결:** `join_sn`과 `join_sn_typ`이 모두 같고, `join_sn_typ`이 `'1'`인지 확인한다. `PT_VCTM`에서 두 값이 `NULL`이면 표본 밖의 피해자다. 피해자를 다른 테이블의 사람과 연결하는 선은 그림에서 생략했다.
- **계약과 사고:** `CT_RLPS`와 `PT_ACCD`를 연결하면 같은 사람의 계약과 사고를 찾는다. **그 계약으로 청구했다는 뜻은 아니다.** 청구와 관련된 계약은 `PT_CONT`에서 확인한다. `PT_CONT`의 증권번호는 `CT_RLPS`에 없을 수 있어 관계선을 넣지 않았다.
- **유효기간:** 그달 마지막 날에 정보가 유효했다는 뜻이며, 보유 계약이라는 뜻은 아니다. 계약 상태와 증권번호의 중복도 확인한다. 데이터 기간 밖은 알 수 없다.
- **해지월:** `NULL`은 기록이 없다는 뜻이며, 해지하지 않았다는 뜻이 아니다. 종료월의 `999912`는 정확한 뜻을 확인하지 못해 그대로 뒀다.
- **`row_id`:** 원본 파일의 행 순서다. 유효기간 테이블과 연결할 때만 쓴다.
- **기관번호:** `com_sn`은 한 사람 안에서만 비교한다. 다른 사람과 번호가 같거나 다르다는 이유로 같은 기관인지 판단하지 않는다.

## 테이블별 전체 컬럼

"NULL 허용"은 DB에 `NULL`을 저장할 수 있는지를 뜻한다. `O`여도 실제 데이터에 `NULL`이 있다는 뜻은 아니다.

### `CT_RLPS` (보험계약관계자정보)

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 원본 행 순서 | `BIGINT` | PK | X |
| `join_sn` | 차주일련번호 | `BIGINT` |  | X |
| `join_sn_typ` | 차주구분 | `VARCHAR(1)` |  | O |
| `sctr_cd` | 업권 | `VARCHAR(2)` |  | O |
| `com_sn` | 기관일련번호 | `BIGINT` |  | O |
| `is_me` | 자사 여부 | `VARCHAR(1)` |  | O |
| `pol_sn` | 증권번호 | `BIGINT` |  | X |
| `ct_rlps_gbn_cd` | 계약자/피보험자 | `VARCHAR(1)` |  | O |
| `ct_in_rltn_cd` | 계약자-피보험자 관계 | `VARCHAR(2)` |  | O |
| `is_indiv` | 개인 여부 | `VARCHAR(1)` |  | O |
| `gis_cd` | 거주지역 | `VARCHAR(2)` |  | O |

### `CT_CONT` (보험계약정보)

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 원본 행 순서 | `BIGINT` | PK | X |
| `sctr_cd` | 업권 | `VARCHAR(2)` |  | O |
| `pol_sn` | 증권번호 | `BIGINT` |  | X |
| `is_grp_ins` | 단체보험 여부 | `VARCHAR(1)` |  | O |
| `ins_gbn_cd` | 보험종류 | `VARCHAR(2)` |  | O |
| `ins_ct_stat_cd` | 계약 상태 | `VARCHAR(2)` |  | O |
| `ct_cncls_dt` | 체결월 | `VARCHAR(6)` |  | O |
| `ct_trmnt_dt` | 해지월 | `VARCHAR(6)` |  | O |
| `ct_st_dt` | 보험 시작월 | `VARCHAR(6)` |  | O |
| `ct_end_dt` | 보험 종료월 | `VARCHAR(6)` |  | O |
| `ct_efctv_dt` | 실효월 | `VARCHAR(6)` |  | O |
| `ct_rst_dt` | 부활월 | `VARCHAR(6)` |  | O |
| `ct_py_amt` | 납입보험료(천원) | `BIGINT` |  | O |
| `ct_py_cycle_cd` | 납입주기 | `VARCHAR(2)` |  | O |
| `ct_py_pd` | 납입기간 | `BIGINT` |  | O |
| `is_ct_digns` | 진단계약 여부 | `VARCHAR(1)` |  | O |
| `ct_jdgmt_cd` | 인수심사 결과 | `VARCHAR(2)` |  | O |
| `ct_chnl_cd` | 가입경로 | `VARCHAR(2)` |  | O |

### `CT_CONT_VALID` (보험계약 유효기간)

**기본키(PK):** `row_id` + `valid_start_ym` · **외래키(FK):** `row_id` → `CT_CONT.row_id`

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 부모 행의 row_id | `BIGINT` | PK, FK | X |
| `valid_start_ym` | 유효기간 시작월 | `VARCHAR(6)` | PK | X |
| `valid_end_ym` | 유효기간 종료월 | `VARCHAR(6)` |  | X |

### `CT_MGG` (보험담보정보)

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 원본 행 순서 | `BIGINT` | PK | X |
| `join_sn` | 차주일련번호 | `BIGINT` |  | X |
| `join_sn_typ` | 차주구분 | `VARCHAR(1)` |  | O |
| `sctr_cd` | 업권 | `VARCHAR(2)` |  | O |
| `pol_sn` | 증권번호 | `BIGINT` |  | X |
| `mgg_grp_cd` | 담보그룹 | `VARCHAR(3)` |  | O |
| `mgg_cd` | 담보 | `VARCHAR(5)` |  | O |
| `mgg_cnt` | 세부담보 건수 | `BIGINT` |  | O |
| `mgg_amt_sum` | 담보금액 합계(천원) | `BIGINT` |  | O |
| `mgg_amt_max` | 담보금액 최대(천원) | `BIGINT` |  | O |
| `mgg_amt_min` | 담보금액 최소(천원) | `BIGINT` |  | O |

### `CT_MGG_VALID` (보험담보 유효기간)

**기본키(PK):** `row_id` + `valid_start_ym` · **외래키(FK):** `row_id` → `CT_MGG.row_id`

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 부모 행의 row_id | `BIGINT` | PK, FK | X |
| `valid_start_ym` | 유효기간 시작월 | `VARCHAR(6)` | PK | X |
| `valid_end_ym` | 유효기간 종료월 | `VARCHAR(6)` |  | X |

### `PT_ACCD` (청구사고정보)

**중복 방지(UNIQUE):** 사고번호 + 청구번호

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 원본 행 순서 | `BIGINT` | PK | X |
| `join_sn` | 차주일련번호 | `BIGINT` |  | X |
| `join_sn_typ` | 차주구분 | `VARCHAR(1)` |  | O |
| `sctr_cd` | 업권 | `VARCHAR(2)` |  | O |
| `com_sn` | 기관일련번호 | `BIGINT` |  | O |
| `is_me` | 자사 여부 | `VARCHAR(1)` |  | O |
| `accd_sn` | 사고일련번호 | `BIGINT` |  | X |
| `req_sn` | 청구일련번호 | `BIGINT` |  | X |
| `is_indiv` | 개인 여부 | `VARCHAR(1)` |  | O |
| `gis_cd` | 거주지역 | `VARCHAR(2)` |  | O |
| `accd_dt` | 사고발생월 | `VARCHAR(6)` |  | O |
| `fst_rpt_dt` | 최초사고접수월 | `VARCHAR(6)` |  | O |
| `accd_gis_cd` | 사고지역 | `VARCHAR(2)` |  | O |
| `in_drv_rltn_cd` | 피보험자-운전자 관계 | `VARCHAR(2)` |  | O |

### `PT_CONT` (청구계약정보)

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 원본 행 순서 | `BIGINT` | PK | X |
| `sctr_cd` | 업권 | `VARCHAR(2)` |  | O |
| `accd_sn` | 사고일련번호 | `BIGINT` |  | X |
| `req_sn` | 청구일련번호 | `BIGINT` |  | X |
| `pol_sn` | 증권번호 | `BIGINT` |  | X |
| `is_grp_ins` | 단체보험 여부 | `VARCHAR(1)` |  | O |
| `ins_gbn_cd` | 보험종류 | `VARCHAR(2)` |  | O |
| `ct_cncls_dt` | 체결월 | `VARCHAR(6)` |  | O |
| `ct_st_dt` | 보험 시작월 | `VARCHAR(6)` |  | O |
| `ct_end_dt` | 보험 종료월 | `VARCHAR(6)` |  | O |
| `ct_in_rltn_cd` | 계약자-피보험자 관계 | `VARCHAR(2)` |  | O |
| `ct_chnl_cd` | 가입경로 | `VARCHAR(2)` |  | O |

### `PT_PMNT` (청구지급사유정보)

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 원본 행 순서 | `BIGINT` | PK | X |
| `accd_sn` | 사고일련번호 | `BIGINT` |  | X |
| `req_sn` | 청구일련번호 | `BIGINT` |  | X |
| `sctr_cd` | 업권 | `VARCHAR(2)` |  | O |
| `pol_sn` | 증권번호 | `BIGINT` |  | X |
| `ins_gbn_cd` | 보험종류 | `VARCHAR(2)` |  | O |
| `vctm_sn` | 피해자물일련번호 | `BIGINT` |  | X |
| `pmnt_resn_cd` | 지급사유 | `VARCHAR(5)` |  | O |
| `pmnt_dt` | 지급월 | `VARCHAR(6)` |  | O |
| `is_pmnt_invst` | 지급조사 여부 | `VARCHAR(1)` |  | O |
| `pmnt_jdgmnt_cd` | 지급심사 결과 | `VARCHAR(2)` |  | O |

### `PT_PMNTDTL` (청구지급상세사유정보)

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 원본 행 순서 | `BIGINT` | PK | X |
| `accd_sn` | 사고일련번호 | `BIGINT` |  | X |
| `req_sn` | 청구일련번호 | `BIGINT` |  | X |
| `sctr_cd` | 업권 | `VARCHAR(2)` |  | O |
| `pol_sn` | 증권번호 | `BIGINT` |  | X |
| `vctm_sn` | 피해자물일련번호 | `BIGINT` |  | X |
| `pmnt_resn_cd` | 지급사유 | `VARCHAR(5)` |  | O |
| `pmnt_dt` | 지급월 | `VARCHAR(6)` |  | O |
| `pmnt_resn_dtl_cd` | 상세지급사유 | `VARCHAR(2)` |  | O |
| `pmnt_dtl_sn` | 상세지급일련번호 | `BIGINT` |  | O |
| `pmnt_amt` | 지급금액(천원) | `BIGINT` |  | X |

### `PT_VCTM` (청구피해자물정보)

**중복 방지(UNIQUE):** 사고번호 + 청구번호 + 피해자물번호

| 컬럼 | 설명 | 타입 | 키 | NULL 허용 |
|---|---|---|---|:---:|
| `row_id` | 원본 행 순서 | `BIGINT` | PK | X |
| `accd_sn` | 사고일련번호 | `BIGINT` |  | X |
| `req_sn` | 청구일련번호 | `BIGINT` |  | X |
| `vctm_sn` | 피해자물일련번호 | `BIGINT` |  | X |
| `join_sn` | 차주일련번호 | `BIGINT` |  | O |
| `join_sn_typ` | 차주구분 | `VARCHAR(1)` |  | O |
| `is_indiv` | 개인 여부 | `VARCHAR(1)` |  | O |
