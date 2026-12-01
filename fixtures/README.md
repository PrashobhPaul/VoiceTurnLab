# Your own recordings

Drop phone recordings here (`.m4a`, `.mp3`, `.ogg`, `.wav`) with **Add file → Upload files**, then point a scenario at them in `scenarios.yaml`:

```yaml
- id: my-hesitation
  gate: hesitation_hold
  pauses_ms: [600, 1200]
  segments:
    - wav: fixtures/move-appointment-part1.m4a   # "I'd like to move my appointment to"
    - pause: "{pause}"
    - wav: fixtures/move-appointment-part2.m4a   # "Thursday afternoon, please."
  expect:
    transcript_any: ["thursday"]
```

Tips:

- Record each half separately so the harness controls the pause exactly. Leading and trailing silence is trimmed automatically.
- Say it the way you really would, with "uh", "actually" and your own accent. That's the point.
- ffmpeg converts the recordings in CI and is installed only when a non-WAV file is present.
