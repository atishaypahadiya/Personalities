# Frozen judging code

Byte-for-byte copies of the judging modules that scored the frontier, compute-matched and tuning tests. Their hashes
are pinned in [frontier-prompt-manifest.json](../frontier-prompt-manifest.json) and
[compute-matched-manifest.json](../compute-matched-manifest.json), and `tests/test_judging_public.py` checks them.
The eval scripts load the copies kept beside the answer keys, so these are for reading and checking.
