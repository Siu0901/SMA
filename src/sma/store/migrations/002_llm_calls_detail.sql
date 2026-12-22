ALTER TABLE llm_calls ADD COLUMN duration_ms INTEGER;
ALTER TABLE llm_calls ADD COLUMN prompt TEXT;
ALTER TABLE llm_calls ADD COLUMN response TEXT;
ALTER TABLE llm_calls ADD COLUMN error TEXT;