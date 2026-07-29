\set ON_ERROR_STOP on
\pset pager off

-- MUTATING WHEN COMMITTED: additive schema migration only. This file does not
-- ingest source rows or modify any existing table. Use -v dry_run=1 first.
BEGIN;

DO $migration_guard$
DECLARE
    existing_tables text;
BEGIN
    SELECT string_agg(c.relname, ', ' ORDER BY c.relname)
    INTO existing_tables
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relkind IN ('r', 'p')
      AND c.relname = ANY (ARRAY[
          'limit_event_ingest_runs',
          'limit_event_partitions',
          'raw_limit_list_d',
          'raw_kpl_list',
          'raw_kpl_concept_cons',
          'raw_stk_auction'
      ]);

    IF existing_tables IS NOT NULL THEN
        RAISE EXCEPTION
            '阶段 B 目标表已存在，拒绝创建不确定的半套结构: %',
            existing_tables;
    END IF;
END
$migration_guard$;

CREATE TABLE limit_event_ingest_runs (
    run_id UUID PRIMARY KEY,
    run_mode VARCHAR(16) NOT NULL,
    source_endpoint VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL,
    start_date VARCHAR(8) NOT NULL,
    end_date VARCHAR(8) NOT NULL,
    code_commit CHAR(40) NOT NULL,
    git_dirty BOOLEAN NOT NULL,
    script_sha256 CHAR(64) NOT NULL,
    manifest_sha256 CHAR(64),
    source_parameters JSONB NOT NULL DEFAULT '{}'::jsonb,
    quality_summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    request_count INTEGER NOT NULL DEFAULT 0,
    received_row_count BIGINT NOT NULL DEFAULT 0,
    written_row_count BIGINT NOT NULL DEFAULT 0,
    published_partition_count INTEGER NOT NULL DEFAULT 0,
    empty_partition_count INTEGER NOT NULL DEFAULT 0,
    failed_partition_count INTEGER NOT NULL DEFAULT 0,
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    error_class VARCHAR(100),
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT limit_event_runs_mode_check
        CHECK (run_mode IN ('probe', 'backfill', 'daily')),
    CONSTRAINT limit_event_runs_endpoint_check
        CHECK (source_endpoint IN (
            'limit_list_d', 'kpl_list', 'kpl_concept_cons', 'stk_auction'
        )),
    CONSTRAINT limit_event_runs_status_check
        CHECK (status IN ('running', 'validated', 'published', 'failed')),
    CONSTRAINT limit_event_runs_date_format_check
        CHECK (start_date ~ '^[0-9]{8}$' AND end_date ~ '^[0-9]{8}$'),
    CONSTRAINT limit_event_runs_date_order_check
        CHECK (start_date <= end_date),
    CONSTRAINT limit_event_runs_hash_check
        CHECK (
            code_commit ~ '^[0-9a-f]{40}$'
            AND script_sha256 ~ '^[0-9a-f]{64}$'
            AND (manifest_sha256 IS NULL OR manifest_sha256 ~ '^[0-9a-f]{64}$')
        ),
    CONSTRAINT limit_event_runs_count_check
        CHECK (
            request_count >= 0
            AND received_row_count >= 0
            AND written_row_count >= 0
            AND written_row_count <= received_row_count
            AND published_partition_count >= 0
            AND empty_partition_count >= 0
            AND failed_partition_count >= 0
        ),
    CONSTRAINT limit_event_runs_time_check
        CHECK (completed_at IS NULL OR completed_at >= started_at),
    CONSTRAINT limit_event_runs_completion_check
        CHECK (
            (status = 'running' AND completed_at IS NULL)
            OR (status <> 'running' AND completed_at IS NOT NULL)
        ),
    UNIQUE (manifest_sha256),
    CONSTRAINT uq_limit_event_run_endpoint UNIQUE (run_id, source_endpoint)
);

CREATE TABLE limit_event_partitions (
    partition_id UUID PRIMARY KEY,
    run_id UUID NOT NULL,
    source_endpoint VARCHAR(32) NOT NULL,
    trade_date VARCHAR(8) NOT NULL,
    partition_key VARCHAR(100) NOT NULL,
    status VARCHAR(16) NOT NULL,
    request_parameters_sha256 CHAR(64) NOT NULL,
    raw_row_count INTEGER NOT NULL,
    validated_row_count INTEGER NOT NULL,
    hit_source_limit BOOLEAN NOT NULL DEFAULT false,
    retry_count INTEGER NOT NULL DEFAULT 0,
    previous_partition_sha256 CHAR(64),
    partition_sha256 CHAR(64),
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ NOT NULL,
    error_class VARCHAR(100),
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_limit_event_partition_run
        FOREIGN KEY (run_id, source_endpoint)
        REFERENCES limit_event_ingest_runs(run_id, source_endpoint)
        ON DELETE RESTRICT,
    CONSTRAINT limit_event_partitions_endpoint_check
        CHECK (source_endpoint IN (
            'limit_list_d', 'kpl_list', 'kpl_concept_cons', 'stk_auction'
        )),
    CONSTRAINT limit_event_partitions_date_format_check
        CHECK (trade_date ~ '^[0-9]{8}$'),
    CONSTRAINT limit_event_partitions_status_check
        CHECK (status IN ('validated', 'published', 'no_change', 'empty', 'failed')),
    CONSTRAINT limit_event_partitions_hash_check
        CHECK (
            request_parameters_sha256 ~ '^[0-9a-f]{64}$'
            AND (
                previous_partition_sha256 IS NULL
                OR previous_partition_sha256 ~ '^[0-9a-f]{64}$'
            )
            AND (
                partition_sha256 IS NULL
                OR partition_sha256 ~ '^[0-9a-f]{64}$'
            )
        ),
    CONSTRAINT limit_event_partitions_count_check
        CHECK (
            raw_row_count >= 0
            AND validated_row_count >= 0
            AND validated_row_count <= raw_row_count
            AND retry_count >= 0
        ),
    CONSTRAINT limit_event_partitions_time_check
        CHECK (completed_at >= started_at),
    CONSTRAINT limit_event_partitions_publish_hash_check
        CHECK (
            status NOT IN ('validated', 'published', 'no_change')
            OR partition_sha256 IS NOT NULL
        ),
    UNIQUE (run_id, source_endpoint, trade_date, partition_key)
);

CREATE INDEX idx_limit_event_partitions_source_date
    ON limit_event_partitions(source_endpoint, trade_date, completed_at DESC);
CREATE INDEX idx_limit_event_partitions_status
    ON limit_event_partitions(status, trade_date);

CREATE TABLE raw_limit_list_d (
    trade_date VARCHAR(8) NOT NULL,
    ts_code VARCHAR(10) NOT NULL,
    industry VARCHAR(100),
    name VARCHAR(100),
    close NUMERIC,
    pct_chg NUMERIC,
    amount NUMERIC,
    limit_amount NUMERIC,
    float_mv NUMERIC,
    total_mv NUMERIC,
    turnover_ratio NUMERIC,
    fd_amount NUMERIC,
    first_time VARCHAR(12),
    last_time VARCHAR(12),
    open_times INTEGER,
    up_stat VARCHAR(30),
    limit_times INTEGER,
    "limit" VARCHAR(1) NOT NULL,
    ingest_run_id UUID NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    available_at TIMESTAMPTZ,
    availability_quality VARCHAR(16) NOT NULL,
    history_quality VARCHAR(32) NOT NULL,
    source_endpoint VARCHAR(32) NOT NULL DEFAULT 'limit_list_d',
    source_row_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (trade_date, ts_code, "limit"),
    CONSTRAINT fk_raw_limit_list_d_run
        FOREIGN KEY (ingest_run_id, source_endpoint)
        REFERENCES limit_event_ingest_runs(run_id, source_endpoint)
        ON DELETE RESTRICT,
    CONSTRAINT raw_limit_list_d_date_check CHECK (trade_date ~ '^[0-9]{8}$'),
    CONSTRAINT raw_limit_list_d_limit_check CHECK ("limit" IN ('U', 'D', 'Z')),
    CONSTRAINT raw_limit_list_d_nonnegative_check CHECK (
        (amount IS NULL OR amount >= 0)
        AND (limit_amount IS NULL OR limit_amount >= 0)
        AND (float_mv IS NULL OR float_mv >= 0)
        AND (total_mv IS NULL OR total_mv >= 0)
        AND (fd_amount IS NULL OR fd_amount >= 0)
        AND (open_times IS NULL OR open_times >= 0)
        AND (limit_times IS NULL OR limit_times >= 0)
    ),
    CONSTRAINT raw_limit_list_d_provenance_check CHECK (
        source_endpoint = 'limit_list_d'
        AND source_row_hash ~ '^[0-9a-f]{64}$'
        AND availability_quality IN ('observed', 'documented', 'inferred', 'unknown')
        AND history_quality IN (
            'observed_forward', 'documented_history',
            'pre_documented_history', 'availability_unknown'
        )
        AND (availability_quality <> 'observed' OR available_at IS NOT NULL)
        AND (history_quality <> 'observed_forward' OR availability_quality = 'observed')
        AND updated_at >= created_at
    )
);

CREATE INDEX idx_raw_limit_list_d_code_date
    ON raw_limit_list_d(ts_code, trade_date);
CREATE INDEX idx_raw_limit_list_d_run ON raw_limit_list_d(ingest_run_id);

CREATE TABLE raw_kpl_list (
    trade_date VARCHAR(8) NOT NULL,
    ts_code VARCHAR(10) NOT NULL,
    name VARCHAR(100),
    lu_time VARCHAR(12),
    ld_time VARCHAR(12),
    open_time VARCHAR(12),
    last_time VARCHAR(12),
    lu_desc TEXT,
    tag VARCHAR(30) NOT NULL,
    theme TEXT,
    net_change NUMERIC,
    bid_amount NUMERIC,
    status VARCHAR(30),
    bid_change NUMERIC,
    bid_turnover NUMERIC,
    lu_bid_vol NUMERIC,
    pct_chg NUMERIC,
    bid_pct_chg NUMERIC,
    rt_pct_chg NUMERIC,
    limit_order NUMERIC,
    amount NUMERIC,
    turnover_rate NUMERIC,
    free_float NUMERIC,
    lu_limit_order NUMERIC,
    ingest_run_id UUID NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    available_at TIMESTAMPTZ,
    availability_quality VARCHAR(16) NOT NULL,
    history_quality VARCHAR(32) NOT NULL,
    source_endpoint VARCHAR(32) NOT NULL DEFAULT 'kpl_list',
    source_row_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (trade_date, ts_code, tag),
    CONSTRAINT fk_raw_kpl_list_run
        FOREIGN KEY (ingest_run_id, source_endpoint)
        REFERENCES limit_event_ingest_runs(run_id, source_endpoint)
        ON DELETE RESTRICT,
    CONSTRAINT raw_kpl_list_date_check CHECK (trade_date ~ '^[0-9]{8}$'),
    CONSTRAINT raw_kpl_list_nonnegative_check CHECK (
        (amount IS NULL OR amount >= 0)
        AND (bid_amount IS NULL OR bid_amount >= 0)
        AND (limit_order IS NULL OR limit_order >= 0)
        AND (free_float IS NULL OR free_float >= 0)
        AND (lu_limit_order IS NULL OR lu_limit_order >= 0)
    ),
    CONSTRAINT raw_kpl_list_provenance_check CHECK (
        source_endpoint = 'kpl_list'
        AND source_row_hash ~ '^[0-9a-f]{64}$'
        AND availability_quality IN ('observed', 'documented', 'inferred', 'unknown')
        AND history_quality IN (
            'observed_forward', 'documented_history',
            'pre_documented_history', 'availability_unknown'
        )
        AND (availability_quality <> 'observed' OR available_at IS NOT NULL)
        AND (history_quality <> 'observed_forward' OR availability_quality = 'observed')
        AND updated_at >= created_at
    )
);

CREATE INDEX idx_raw_kpl_list_code_date ON raw_kpl_list(ts_code, trade_date);
CREATE INDEX idx_raw_kpl_list_run ON raw_kpl_list(ingest_run_id);

CREATE TABLE raw_kpl_concept_cons (
    trade_date VARCHAR(8) NOT NULL,
    ts_code VARCHAR(20) NOT NULL,
    name VARCHAR(200),
    con_name VARCHAR(100),
    con_code VARCHAR(20) NOT NULL,
    "desc" TEXT,
    hot_num INTEGER,
    ingest_run_id UUID NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    available_at TIMESTAMPTZ,
    availability_quality VARCHAR(16) NOT NULL,
    history_quality VARCHAR(32) NOT NULL,
    source_endpoint VARCHAR(32) NOT NULL DEFAULT 'kpl_concept_cons',
    source_row_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (trade_date, ts_code, con_code),
    CONSTRAINT fk_raw_kpl_concept_cons_run
        FOREIGN KEY (ingest_run_id, source_endpoint)
        REFERENCES limit_event_ingest_runs(run_id, source_endpoint)
        ON DELETE RESTRICT,
    CONSTRAINT raw_kpl_concept_cons_date_check CHECK (trade_date ~ '^[0-9]{8}$'),
    CONSTRAINT raw_kpl_concept_cons_hot_num_check
        CHECK (hot_num IS NULL OR hot_num >= 0),
    CONSTRAINT raw_kpl_concept_cons_provenance_check CHECK (
        source_endpoint = 'kpl_concept_cons'
        AND source_row_hash ~ '^[0-9a-f]{64}$'
        AND availability_quality IN ('observed', 'documented', 'inferred', 'unknown')
        AND history_quality IN (
            'observed_forward', 'documented_history',
            'pre_documented_history', 'availability_unknown'
        )
        AND (availability_quality <> 'observed' OR available_at IS NOT NULL)
        AND (history_quality <> 'observed_forward' OR availability_quality = 'observed')
        AND updated_at >= created_at
    )
);

CREATE INDEX idx_raw_kpl_concept_stock_date
    ON raw_kpl_concept_cons(con_code, trade_date);
CREATE INDEX idx_raw_kpl_concept_theme_date
    ON raw_kpl_concept_cons(ts_code, trade_date);
CREATE INDEX idx_raw_kpl_concept_run
    ON raw_kpl_concept_cons(ingest_run_id);

CREATE TABLE raw_stk_auction (
    trade_date VARCHAR(8) NOT NULL,
    ts_code VARCHAR(20) NOT NULL,
    vol NUMERIC,
    price NUMERIC,
    amount NUMERIC,
    pre_close NUMERIC,
    turnover_rate NUMERIC,
    volume_ratio NUMERIC,
    float_share NUMERIC,
    ingest_run_id UUID NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL,
    available_at TIMESTAMPTZ,
    availability_quality VARCHAR(16) NOT NULL,
    history_quality VARCHAR(32) NOT NULL,
    source_endpoint VARCHAR(32) NOT NULL DEFAULT 'stk_auction',
    source_row_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (trade_date, ts_code),
    CONSTRAINT fk_raw_stk_auction_run
        FOREIGN KEY (ingest_run_id, source_endpoint)
        REFERENCES limit_event_ingest_runs(run_id, source_endpoint)
        ON DELETE RESTRICT,
    CONSTRAINT raw_stk_auction_date_check CHECK (trade_date ~ '^[0-9]{8}$'),
    CONSTRAINT raw_stk_auction_nonnegative_check CHECK (
        (vol IS NULL OR vol >= 0)
        AND (price IS NULL OR price >= 0)
        AND (amount IS NULL OR amount >= 0)
        AND (float_share IS NULL OR float_share >= 0)
    ),
    CONSTRAINT raw_stk_auction_provenance_check CHECK (
        source_endpoint = 'stk_auction'
        AND source_row_hash ~ '^[0-9a-f]{64}$'
        AND availability_quality IN ('observed', 'documented', 'inferred', 'unknown')
        AND history_quality IN (
            'observed_forward', 'documented_history',
            'pre_documented_history', 'availability_unknown'
        )
        AND (availability_quality <> 'observed' OR available_at IS NOT NULL)
        AND (history_quality <> 'observed_forward' OR availability_quality = 'observed')
        AND updated_at >= created_at
    )
);

CREATE INDEX idx_raw_stk_auction_code_date
    ON raw_stk_auction(ts_code, trade_date);
CREATE INDEX idx_raw_stk_auction_run ON raw_stk_auction(ingest_run_id);

COMMENT ON TABLE limit_event_ingest_runs IS
    '涨停事件四源采集运行台账；一行对应一个接口的一次探针、回补或每日运行';
COMMENT ON TABLE limit_event_partitions IS
    '涨停事件采集分区审计日志；追加记录请求、校验、发布状态和前后哈希';
COMMENT ON TABLE raw_limit_list_d IS
    'Tushare limit_list_d 原始涨停、跌停和炸板分区；金额与市值均保留源端元口径';
COMMENT ON TABLE raw_kpl_list IS
    'Tushare kpl_list 原始榜单；标签间不在原始层互相去重';
COMMENT ON TABLE raw_kpl_concept_cons IS
    'Tushare kpl_concept_cons 历史题材成分；ts_code 为题材代码，con_code 为证券代码';
COMMENT ON TABLE raw_stk_auction IS
    'Tushare stk_auction 全证券集合竞价原始结果；vol 为股，amount 为元，float_share 为万股';

\if :{?dry_run}
\echo 'dry_run 已启用：回滚涨停事件原始层建表迁移'
ROLLBACK;
\else
COMMIT;
\endif
