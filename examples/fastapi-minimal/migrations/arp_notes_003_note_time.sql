-- K§14: the wall-clock time of a note, 'HH:MM' (24-hour, no zone), beside note_date.
-- Nullable: NULL = no time known. A time needs a date (the core refuses a note with a time and no
-- date; the CHECK below only guards the format). Separate from 001 so a database that already
-- applied 001 and 002 still gets the column. Idempotent.
ALTER TABLE notes ADD COLUMN IF NOT EXISTS note_time TEXT
    CHECK (note_time IS NULL OR note_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$');
