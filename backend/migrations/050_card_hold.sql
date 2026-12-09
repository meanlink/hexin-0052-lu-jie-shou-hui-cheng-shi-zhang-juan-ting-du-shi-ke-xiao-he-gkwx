-- 35 秒白桦长卷卡：正常场次复核门槛与计算中断的“暂扣”状态。
-- 原状态机只有 queued/blocked/ready/witnessed；复核误差超阈值或算卡中断时
-- 卡片需要暂扣（held）：时刻表仍已落表（含街角车摊停读点），但不得见证/签发。
ALTER TABLE guide_cards DROP CONSTRAINT IF EXISTS guide_cards_state_check;
ALTER TABLE guide_cards
    ADD CONSTRAINT guide_cards_state_check
    CHECK (state IN ('queued', 'blocked', 'ready', 'witnessed', 'held'));

-- 暂扣原因：verification_mae_exceeded（换正常场次复核误差超过 500ms）
-- 或 calculation_interrupted（算卡过程中断/失败）。
ALTER TABLE guide_cards ADD COLUMN IF NOT EXISTS hold_reason text;
-- 最近一次核对使用的正常彩排组留痕 MAE（毫秒），与 jobs.result / 出卡响应一致。
ALTER TABLE guide_cards ADD COLUMN IF NOT EXISTS check_mae_ms double precision;
ALTER TABLE guide_cards ADD COLUMN IF NOT EXISTS checked_at timestamptz;
-- 版本纪律：同一张卡只保留一个有效时刻版本；重复执行只回读原表，不新增停读点。
ALTER TABLE guide_cards ADD COLUMN IF NOT EXISTS calc_version integer NOT NULL DEFAULT 1;
-- 可选幂等键：同一逻辑申请重复提交时返回原卡与原任务，绝不生成第二版。
ALTER TABLE guide_cards ADD COLUMN IF NOT EXISTS idempotency_key text;
CREATE UNIQUE INDEX IF NOT EXISTS guide_cards_idempotency_key_uidx
    ON guide_cards(idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS guide_cards_scroll_state_idx
    ON guide_cards(scroll_code, state);
