# channel metrics

`pull.py` reads each channel's public numbers once a day with that channel's own upload token and writes
`metrics/<channel>.json` at the repo root (workflow "channel-metrics"). Any manager run can then read a
video's views day by day from a clone, without the PC or Studio.

- Per video: title, length, kind (short when 180 s or less), privacy, `public_since`, a row a day
  `[date, views, likes, comments]` for its first 30 days, and `last`.
- Per channel: a row a day `[date, subscribers, views, videos]`.
- Not here: retention, click-through, viewed-vs-swiped, traffic sources. Those need the
  `yt-analytics.readonly` scope on each account's token.
- Nothing on YouTube is changed. A token that answers for a different channel is refused.

Tests: `python -m pytest -q tests` (no network).
