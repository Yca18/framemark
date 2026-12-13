"""Timestamp strings the registry accepts and refuses (framemark.registry.parse_timestamp). The
extension's port is checked against Python over these (tests/test_extension_trust.py). Keep in
step with the registry server's own timestamp tests."""

ACCEPTED = [
    "2026-06-01T00:00:00+00:00",
    "2026-06-01T00:00:00Z",
    "2026-06-01T00:00:00-00:00",
    "2026-06-01T12:34:56.5+00:00",
    "2026-06-01T12:34:56.123456+05:30",
    "2026-06-01T12:34:56.000001-08:00",
    "2024-02-29T23:59:59+23:59",
    "2026-12-01T02:05:46+00:00",                  # as in the production log
]

REJECTED = [
    "2026-06-01T00:00:00.+00:00",                 # 3.12 accepts, 3.13.14+ rejects
    "2026-06-01T00:00.+00:00",                    # likewise, after minutes
    "2026-06-01T00:00:00+00:00:00.000001",        # 3.12 folds into UTC, 3.13.14+ keeps the µs
    "2026-06-01T00:00:00+00:00:01",               # offsets with seconds
    "2026-06-01T00:00:00",                        # naive
    "2026-06-01",
    "2026-06-01 00:00:00+00:00",                  # space separator
    "2026-06-01T00:00:00,5+00:00",                # comma decimal mark
    "2026-06-01T00:00:00+0000",                   # offset without colon
    "20260601T000000Z",                           # basic format
    "2026-06-01T00:00+00:00",                     # no seconds
    "2026-06-01T00:00:00.1234567+00:00",          # more than microseconds
    "2026-06-01T00:00:00z",
    "2026-06-01t00:00:00Z",
    "2026-06-01T00:00:00+00:00\n",
    " 2026-06-01T00:00:00+00:00",
    "２０２６-06-01T00:00:00+00:00",               # non-ASCII digits
    "2026-06-01T24:00:00+00:00",
    "2026-02-30T00:00:00+00:00",
    "2026-06-01T00:00:00+24:00",
    "2026-06-01T00:00:00+05:60",
    "",
]
