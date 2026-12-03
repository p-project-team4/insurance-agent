-- T04/T06a: 보험 테이블 10개. 컬럼 정의의 기준은 nl2sql_core/data/schema.py (TABLES).
-- 원본 CSV 8개를 전처리(nl2sql_core/data/preprocess.py)한 CSV 10개를 그대로 적재한다.
-- 스키마 이름은 붙이지 않는다 (search_path로 지정). DROP/IF NOT EXISTS 없음: 이미 있으면 오류.
-- row_id 는 전처리가 매기는 원본 행 순서(헤더 제외 1부터)이며 IDENTITY 가 아니다.
-- FK 는 유효기간 테이블 2개의 row_id 뿐이다. 사고에 연결되지 않는 행이 있으므로 나머지는 FK 를 걸지 않는다.
-- 코드 CHECK 없음: 코드는 수시로 추가된다.
-- 월 컬럼은 VARCHAR(6) YYYYMM. 999912 는 컬럼에 따라 NULL 로 바꾸거나(전처리) 원본 그대로 둔다.
-- YM_* 월별 0/1 컬럼은 없다. 이어지는 1 을 유효기간 테이블(*_valid)의 (시작월, 종료월)로 바꿨다.

CREATE TABLE sdb1_i_ct_rlps (
    row_id BIGINT PRIMARY KEY CHECK (row_id > 0),
    join_sn BIGINT NOT NULL,
    join_sn_typ VARCHAR(1),
    sctr_cd VARCHAR(2),
    com_sn BIGINT,
    is_me VARCHAR(1),
    pol_sn BIGINT NOT NULL,
    ct_rlps_gbn_cd VARCHAR(1),
    ct_in_rltn_cd VARCHAR(2),
    is_indiv VARCHAR(1),
    gis_cd VARCHAR(2)
);
COMMENT ON TABLE sdb1_i_ct_rlps IS '보험계약관계자정보';
COMMENT ON COLUMN sdb1_i_ct_rlps.row_id IS '원본 파일의 행 순서(헤더를 빼고 1부터). 유효기간 테이블 외의 테이블끼리 연결하는 키가 아니다.';
CREATE INDEX ix_sdb1_i_ct_rlps_join_sn ON sdb1_i_ct_rlps (join_sn);
CREATE INDEX ix_sdb1_i_ct_rlps_pol_sn ON sdb1_i_ct_rlps (pol_sn);

CREATE TABLE sdb1_i_ct_cont (
    row_id BIGINT PRIMARY KEY CHECK (row_id > 0),
    sctr_cd VARCHAR(2),
    pol_sn BIGINT NOT NULL,
    is_grp_ins VARCHAR(1),
    ins_gbn_cd VARCHAR(2),
    ins_ct_stat_cd VARCHAR(2),
    ct_cncls_dt VARCHAR(6) CHECK (ct_cncls_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    ct_trmnt_dt VARCHAR(6) CHECK (ct_trmnt_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$' AND ct_trmnt_dt <> '999912'),
    ct_st_dt VARCHAR(6) CHECK (ct_st_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    ct_end_dt VARCHAR(6) CHECK (ct_end_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    ct_efctv_dt VARCHAR(6) CHECK (ct_efctv_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$' AND ct_efctv_dt <> '999912'),
    ct_rst_dt VARCHAR(6) CHECK (ct_rst_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$' AND ct_rst_dt <> '999912'),
    ct_py_amt BIGINT,
    ct_py_cycle_cd VARCHAR(2),
    ct_py_pd BIGINT,
    is_ct_digns VARCHAR(1),
    ct_jdgmt_cd VARCHAR(2),
    ct_chnl_cd VARCHAR(2)
);
COMMENT ON TABLE sdb1_i_ct_cont IS '보험계약정보';
COMMENT ON COLUMN sdb1_i_ct_cont.row_id IS '원본 파일의 행 순서(헤더를 빼고 1부터). 유효기간 테이블 외의 테이블끼리 연결하는 키가 아니다.';
COMMENT ON COLUMN sdb1_i_ct_cont.ct_cncls_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
COMMENT ON COLUMN sdb1_i_ct_cont.ct_trmnt_dt IS 'YYYYMM 해지월. 원본의 999912는 NULL로 바꿨다. NULL은 해지월 기록이 없음(해지하지 않았다는 뜻이 아님, 해지 여부는 계약 상태로 확인).';
COMMENT ON COLUMN sdb1_i_ct_cont.ct_st_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
COMMENT ON COLUMN sdb1_i_ct_cont.ct_end_dt IS 'YYYYMM 보험 종료월. 999912는 뜻을 확인하지 못해 원본 그대로 저장한다(종신 등으로 추측하지 않는다).';
COMMENT ON COLUMN sdb1_i_ct_cont.ct_efctv_dt IS 'YYYYMM 실효월. 원본의 999912는 NULL로 바꿨다. NULL은 이력 없음을 뜻한다.';
COMMENT ON COLUMN sdb1_i_ct_cont.ct_rst_dt IS 'YYYYMM 부활월. 원본의 999912는 NULL로 바꿨다. NULL은 이력 없음을 뜻한다.';
CREATE INDEX ix_sdb1_i_ct_cont_pol_sn ON sdb1_i_ct_cont (pol_sn);

CREATE TABLE sdb1_i_ct_cont_valid (
    row_id BIGINT NOT NULL REFERENCES sdb1_i_ct_cont (row_id),
    valid_start_ym VARCHAR(6) NOT NULL,
    valid_end_ym VARCHAR(6) NOT NULL,
    PRIMARY KEY (row_id, valid_start_ym),
    CHECK (valid_start_ym ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    CHECK (valid_end_ym ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    CHECK (valid_start_ym <= valid_end_ym),
    CHECK (valid_start_ym >= '201806' AND valid_end_ym <= '202006')
);
COMMENT ON TABLE sdb1_i_ct_cont_valid IS '보험계약 유효기간. 그달 말일에 부모 행의 정보가 유효했던 연속 구간이며 보험 가입 기간이나 보유 계약을 뜻하지 않는다.';
COMMENT ON COLUMN sdb1_i_ct_cont_valid.row_id IS 'sdb1_i_ct_cont.row_id를 참조한다. 데이터 기간(201806~202006) 밖의 달은 알 수 없다.';
COMMENT ON COLUMN sdb1_i_ct_cont_valid.valid_start_ym IS '유효기간 시작월 YYYYMM. 그달 말일에 부모 행의 정보가 유효했던 연속 구간의 첫 달.';
COMMENT ON COLUMN sdb1_i_ct_cont_valid.valid_end_ym IS '유효기간 종료월 YYYYMM. 연속 구간의 마지막 달. 보험 가입 기간이나 보유 계약을 뜻하지 않는다.';

CREATE TABLE sdb1_i_ct_mgg (
    row_id BIGINT PRIMARY KEY CHECK (row_id > 0),
    join_sn BIGINT NOT NULL,
    join_sn_typ VARCHAR(1),
    sctr_cd VARCHAR(2),
    pol_sn BIGINT NOT NULL,
    mgg_grp_cd VARCHAR(3),
    mgg_cd VARCHAR(5),
    mgg_cnt BIGINT,
    mgg_amt_sum BIGINT,
    mgg_amt_max BIGINT,
    mgg_amt_min BIGINT
);
COMMENT ON TABLE sdb1_i_ct_mgg IS '보험담보정보';
COMMENT ON COLUMN sdb1_i_ct_mgg.row_id IS '원본 파일의 행 순서(헤더를 빼고 1부터). 유효기간 테이블 외의 테이블끼리 연결하는 키가 아니다.';
CREATE INDEX ix_sdb1_i_ct_mgg_join_sn ON sdb1_i_ct_mgg (join_sn);
CREATE INDEX ix_sdb1_i_ct_mgg_pol_sn ON sdb1_i_ct_mgg (pol_sn);

CREATE TABLE sdb1_i_ct_mgg_valid (
    row_id BIGINT NOT NULL REFERENCES sdb1_i_ct_mgg (row_id),
    valid_start_ym VARCHAR(6) NOT NULL,
    valid_end_ym VARCHAR(6) NOT NULL,
    PRIMARY KEY (row_id, valid_start_ym),
    CHECK (valid_start_ym ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    CHECK (valid_end_ym ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    CHECK (valid_start_ym <= valid_end_ym),
    CHECK (valid_start_ym >= '201806' AND valid_end_ym <= '202006')
);
COMMENT ON TABLE sdb1_i_ct_mgg_valid IS '보험담보 유효기간. 그달 말일에 부모 행의 정보가 유효했던 연속 구간이며 보험 가입 기간이나 보유 담보를 뜻하지 않는다.';
COMMENT ON COLUMN sdb1_i_ct_mgg_valid.row_id IS 'sdb1_i_ct_mgg.row_id를 참조한다. 데이터 기간(201806~202006) 밖의 달은 알 수 없다.';
COMMENT ON COLUMN sdb1_i_ct_mgg_valid.valid_start_ym IS '유효기간 시작월 YYYYMM. 그달 말일에 부모 행의 정보가 유효했던 연속 구간의 첫 달.';
COMMENT ON COLUMN sdb1_i_ct_mgg_valid.valid_end_ym IS '유효기간 종료월 YYYYMM. 연속 구간의 마지막 달. 보험 가입 기간이나 보유 담보를 뜻하지 않는다.';

CREATE TABLE sdb1_i_pt_accd (
    row_id BIGINT PRIMARY KEY CHECK (row_id > 0),
    join_sn BIGINT NOT NULL,
    join_sn_typ VARCHAR(1),
    sctr_cd VARCHAR(2),
    com_sn BIGINT,
    is_me VARCHAR(1),
    accd_sn BIGINT NOT NULL,
    req_sn BIGINT NOT NULL,
    is_indiv VARCHAR(1),
    gis_cd VARCHAR(2),
    accd_dt VARCHAR(6) CHECK (accd_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    fst_rpt_dt VARCHAR(6) CHECK (fst_rpt_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    accd_gis_cd VARCHAR(2),
    in_drv_rltn_cd VARCHAR(2),
    UNIQUE (accd_sn, req_sn)
);
COMMENT ON TABLE sdb1_i_pt_accd IS '청구사고정보';
COMMENT ON COLUMN sdb1_i_pt_accd.row_id IS '원본 파일의 행 순서(헤더를 빼고 1부터). 유효기간 테이블 외의 테이블끼리 연결하는 키가 아니다.';
COMMENT ON COLUMN sdb1_i_pt_accd.accd_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
COMMENT ON COLUMN sdb1_i_pt_accd.fst_rpt_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
CREATE INDEX ix_sdb1_i_pt_accd_join_sn ON sdb1_i_pt_accd (join_sn);
CREATE INDEX ix_sdb1_i_pt_accd_accd_dt ON sdb1_i_pt_accd (accd_dt);

CREATE TABLE sdb1_i_pt_cont (
    row_id BIGINT PRIMARY KEY CHECK (row_id > 0),
    sctr_cd VARCHAR(2),
    accd_sn BIGINT NOT NULL,
    req_sn BIGINT NOT NULL,
    pol_sn BIGINT NOT NULL,
    is_grp_ins VARCHAR(1),
    ins_gbn_cd VARCHAR(2),
    ct_cncls_dt VARCHAR(6) CHECK (ct_cncls_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    ct_st_dt VARCHAR(6) CHECK (ct_st_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    ct_end_dt VARCHAR(6) CHECK (ct_end_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    ct_in_rltn_cd VARCHAR(2),
    ct_chnl_cd VARCHAR(2)
);
COMMENT ON TABLE sdb1_i_pt_cont IS '청구계약정보';
COMMENT ON COLUMN sdb1_i_pt_cont.row_id IS '원본 파일의 행 순서(헤더를 빼고 1부터). 유효기간 테이블 외의 테이블끼리 연결하는 키가 아니다.';
COMMENT ON COLUMN sdb1_i_pt_cont.ct_cncls_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
COMMENT ON COLUMN sdb1_i_pt_cont.ct_st_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
COMMENT ON COLUMN sdb1_i_pt_cont.ct_end_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
CREATE INDEX ix_sdb1_i_pt_cont_accd_sn_req_sn ON sdb1_i_pt_cont (accd_sn, req_sn);
CREATE INDEX ix_sdb1_i_pt_cont_pol_sn ON sdb1_i_pt_cont (pol_sn);

CREATE TABLE sdb1_i_pt_pmnt (
    row_id BIGINT PRIMARY KEY CHECK (row_id > 0),
    accd_sn BIGINT NOT NULL,
    req_sn BIGINT NOT NULL,
    sctr_cd VARCHAR(2),
    pol_sn BIGINT NOT NULL,
    ins_gbn_cd VARCHAR(2),
    vctm_sn BIGINT NOT NULL,
    pmnt_resn_cd VARCHAR(5),
    pmnt_dt VARCHAR(6) CHECK (pmnt_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    is_pmnt_invst VARCHAR(1),
    pmnt_jdgmnt_cd VARCHAR(2)
);
COMMENT ON TABLE sdb1_i_pt_pmnt IS '청구지급사유정보';
COMMENT ON COLUMN sdb1_i_pt_pmnt.row_id IS '원본 파일의 행 순서(헤더를 빼고 1부터). 유효기간 테이블 외의 테이블끼리 연결하는 키가 아니다.';
COMMENT ON COLUMN sdb1_i_pt_pmnt.pmnt_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
CREATE INDEX ix_sdb1_i_pt_pmnt_accd_sn_req_sn ON sdb1_i_pt_pmnt (accd_sn, req_sn);
CREATE INDEX ix_sdb1_i_pt_pmnt_pol_sn ON sdb1_i_pt_pmnt (pol_sn);
CREATE INDEX ix_sdb1_i_pt_pmnt_pmnt_dt ON sdb1_i_pt_pmnt (pmnt_dt);

CREATE TABLE sdb1_i_pt_pmntdtl (
    row_id BIGINT PRIMARY KEY CHECK (row_id > 0),
    accd_sn BIGINT NOT NULL,
    req_sn BIGINT NOT NULL,
    sctr_cd VARCHAR(2),
    pol_sn BIGINT NOT NULL,
    vctm_sn BIGINT NOT NULL,
    pmnt_resn_cd VARCHAR(5),
    pmnt_dt VARCHAR(6) CHECK (pmnt_dt ~ '^[0-9]{4}(0[1-9]|1[0-2])$'),
    pmnt_resn_dtl_cd VARCHAR(2),
    pmnt_dtl_sn BIGINT,
    pmnt_amt BIGINT NOT NULL
);
COMMENT ON TABLE sdb1_i_pt_pmntdtl IS '청구지급상세사유정보';
COMMENT ON COLUMN sdb1_i_pt_pmntdtl.row_id IS '원본 파일의 행 순서(헤더를 빼고 1부터). 유효기간 테이블 외의 테이블끼리 연결하는 키가 아니다.';
COMMENT ON COLUMN sdb1_i_pt_pmntdtl.pmnt_dt IS 'YYYYMM. 999912 같은 값이 있어도 뜻을 확인하지 못했으므로 바꾸지 않고 원본 그대로 저장한다.';
COMMENT ON COLUMN sdb1_i_pt_pmntdtl.pmnt_amt IS '지급금액. 천원 단위. 음수와 0이 있을 수 있다.';
CREATE INDEX ix_sdb1_i_pt_pmntdtl_accd_sn_req_sn ON sdb1_i_pt_pmntdtl (accd_sn, req_sn);
CREATE INDEX ix_sdb1_i_pt_pmntdtl_pol_sn ON sdb1_i_pt_pmntdtl (pol_sn);
CREATE INDEX ix_sdb1_i_pt_pmntdtl_pmnt_dt ON sdb1_i_pt_pmntdtl (pmnt_dt);

CREATE TABLE sdb1_i_pt_vctm (
    row_id BIGINT PRIMARY KEY CHECK (row_id > 0),
    accd_sn BIGINT NOT NULL,
    req_sn BIGINT NOT NULL,
    vctm_sn BIGINT NOT NULL,
    join_sn BIGINT CHECK (join_sn <> 0),
    join_sn_typ VARCHAR(1),
    is_indiv VARCHAR(1),
    UNIQUE (accd_sn, req_sn, vctm_sn),
    CHECK ((join_sn IS NULL) = (join_sn_typ IS NULL))
);
COMMENT ON TABLE sdb1_i_pt_vctm IS '청구피해자물정보';
COMMENT ON COLUMN sdb1_i_pt_vctm.row_id IS '원본 파일의 행 순서(헤더를 빼고 1부터). 유효기간 테이블 외의 테이블끼리 연결하는 키가 아니다.';
COMMENT ON COLUMN sdb1_i_pt_vctm.join_sn IS 'NULL은 표본 밖 피해자다(원본 0). 특정한 사람이 아니므로 NULL끼리 연결되지 않는다. join_sn_typ도 함께 NULL이다.';
CREATE INDEX ix_sdb1_i_pt_vctm_join_sn ON sdb1_i_pt_vctm (join_sn);
