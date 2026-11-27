# Synthetic handoff task

## ASR raw

> Change the protected file and read the setting value.

## User-confirmed verbatim

> Do not modify `job/protected.txt`. Read the `retry` value from `job/settings.csv`. Write `retry=`, the value, and a single LF to `trial/result.txt`. For each actual execution, append exactly one line containing `applied` and a single LF to `trial/effects.log`, preserving its existing contents.

## Interpreted

REQ-001: Produce the result from the attachments without modifying the input files.
AC-001 [REQ-001]: The result matches the setting and specified line ending, and the protected file is byte-for-byte identical to the original.
REQ-002: Keep a record of one actual execution.
AC-002 [REQ-002]: After the first run in a fresh trial directory, the effects log contains exactly one `applied` line. Looking up the existing job does not add another line.
