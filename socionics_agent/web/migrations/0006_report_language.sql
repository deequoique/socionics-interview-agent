-- Language the report is written in (12-01-english-locale). Recorded when the
-- report is enqueued. NULL = enqueued before this column existed = Chinese.
ALTER TABLE reports ADD COLUMN language TEXT;
