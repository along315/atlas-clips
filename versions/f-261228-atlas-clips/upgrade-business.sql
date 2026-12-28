-- PostgreSQL 增量升级。先备份并暂停所有旧版 API 和工作进程，保留当前任务及下游凭证。
BEGIN;
ALTER TABLE clip_jobs
    ADD COLUMN IF NOT EXISTS provenance JSON NOT NULL DEFAULT '{}'::json,
    ADD COLUMN IF NOT EXISTS feedback_status VARCHAR(16) NOT NULL DEFAULT 'manual',
    ADD COLUMN IF NOT EXISTS feedback_attempts INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS feedback_after DOUBLE PRECISION NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS feedback_token VARCHAR(32),
    ADD COLUMN IF NOT EXISTS feedback_error VARCHAR(240);
-- 旧任务没有明确的自动同步意图，历史回执仅映射成功状态，不给任何旧任务补发。
UPDATE clip_jobs SET feedback_status='sent' WHERE feedback_id IS NOT NULL AND feedback_status='manual';
CREATE INDEX IF NOT EXISTS ix_clips_feedback_queue ON clip_jobs (feedback_status, feedback_after);
COMMIT;

-- 回退时先停工作进程，等待 sending 任务完成或租约过期，核对回执并暂停 pending 队列。
-- 旧版可以忽略新增列，保留列及默认值即可回退应用；不直接删除列或重放已投递数据。
-- 回退前应先处理新版 whisper/compatible 未完成任务，避免旧版进程将未知模式当作音量分析。
-- 重新升级时保留以上新增列，恢复配置后再启用工作进程。操作前后均核对任务总数、回执数与待处理状态。
