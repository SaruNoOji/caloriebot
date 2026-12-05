-- Voice messages (PROJECT §3.1a): the Telegram file id is kept until processed; audio is never stored.
ALTER TABLE inbox ADD COLUMN voice_file_id TEXT;
ALTER TABLE inbox ADD COLUMN voice_seconds INTEGER;
