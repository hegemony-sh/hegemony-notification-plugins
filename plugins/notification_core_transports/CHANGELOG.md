# Changelog

## 0.4.0 (2026-12-13)

### Features

- add an email CA setting and an HTML alternative part (49f3819)

### Bug fixes

- keep the title in the text when generic keys collide (d08958f)
- read Shoutrrr URL keys as Shoutrrr does, keep a bodiless title (39cc3b3)
- retry webhook 429s and never follow redirects (7de8d83)
- send Shoutrrr titles separately, URL via environment (4075620)


## 0.3.6 (2026-12-13)

### Bug fixes

- redact Slack and Pushover tokens Shoutrrr rebuilds (1a1c670)
- redact short and re-encoded Shoutrrr URL tokens (4000197)
- keep Shoutrrr URL tokens out of send errors (3028447)
- set Date and Message-ID on email notifications (c43465f)
