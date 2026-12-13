## [0.4.0](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.3.6...v0.4.0) (2026-12-13)

### Features

* **core-transports:** add an email CA setting and an HTML alternative part ([49f3819](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/49f38195902546b90e132550042a2b099809be28))

### Bug Fixes

* **core-transports:** keep the title in the text when generic keys collide ([d08958f](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/d08958fc4f7330e7473196cdd0a5544fd839c7db))
* **core-transports:** read Shoutrrr URL keys as Shoutrrr does, keep a bodiless title ([39cc3b3](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/39cc3b3b8e9633ea6aa49032104760577c8c8204))
* **core-transports:** retry webhook 429s and never follow redirects ([7de8d83](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/7de8d834b4e9c1a2c91d470951242bb8826d83f7))
* **core-transports:** send Shoutrrr titles separately, URL via environment ([4075620](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/4075620d81accbbb755bcb05ebb0416eb12616b4))


### Package versions at this tag

| Package | Version | Published by this release |
| --- | --- | --- |
| `hegemony-notification-sdk` | 0.3.5 |  |
| `hegemony-notification-core-transports` | 0.4.0 | yes |
| `hegemony-notification-shoutrrr-presets` | 0.3.5 |  |
| `hegemony-notification-webhook-presets` | 0.3.5 |  |

## [0.3.6](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.3.5...v0.3.6) (2026-12-13)

### Bug Fixes

* **core-transports:** keep Shoutrrr URL tokens out of send errors ([3028447](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/302844725351e7f3270f979a4010a69971b92bb8))
* **core-transports:** redact short and re-encoded Shoutrrr URL tokens ([4000197](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/400019714fa9a7117d941f1d4b877407f6a6b73b))
* **core-transports:** redact Slack and Pushover tokens Shoutrrr rebuilds ([1a1c670](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/1a1c670bb6c8e788e3a69382ed2760eb71cedef5))
* **core-transports:** set Date and Message-ID on email notifications ([c43465f](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/c43465fa8c7995c85d58c1548440ce6c180c638e))


### Package versions at this tag

| Package | Version | Published by this release |
| --- | --- | --- |
| `hegemony-notification-sdk` | 0.3.5 |  |
| `hegemony-notification-core-transports` | 0.3.6 | yes |
| `hegemony-notification-shoutrrr-presets` | 0.3.5 |  |
| `hegemony-notification-webhook-presets` | 0.3.5 |  |

## [0.3.5](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.3.4...v0.3.5) (2026-12-03)

### Bug Fixes

* **webhook:** keep the raw URL out of URL error tracebacks ([c1173b2](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/c1173b2bac6eef6225ae9f563331cbf82087b481))
* **webhook:** refuse a webhook URL with no host or a bad port ([5b70536](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/5b70536ad7ba20ccc24c2e76b2cc41c090679236))

## [0.3.4](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.3.3...v0.3.4) (2026-11-29)

### Bug Fixes

* match release files against SHA256SUMS exactly ([26415c1](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/26415c1a7a9ea4b14c882d2889a3ed22d0041f14))

## [0.3.3](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.3.2...v0.3.3) (2026-11-06)

### Bug Fixes

* **webhook:** redact credentials parsed as URL schemes ([6b24f6d](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/6b24f6df808dc8d376f155e9bb0083bcc6c24e87))
* **webhook:** redact userinfo when the hostname is missing ([35c9ee4](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/35c9ee4cad3714f9611e8cbbbe7e2fbd792955e2))

## [0.3.2](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.3.1...v0.3.2) (2026-10-26)

### Bug Fixes

* **deps:** raise the aiosmtplib floor past its advisories ([b854cb9](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/b854cb920c7098a647d6c48ee2523ed20f106926))

## [0.3.1](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.3.0...v0.3.1) (2026-10-26)

### Bug Fixes

* **deps:** upgrade virtualenv to 21.14.13 for two public advisories ([04de771](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/04de771d6b79322c02255be1c1eea1db05ce5cdf))
* **packaging:** ship the AGPL-3.0 text in every wheel ([4d05ae6](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/4d05ae62577b4396e62cd8a6a2e5c09ebeaac74a))
* **release:** stop release comments from failing a published release ([53c5165](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/53c5165e578a04ca20a52dea2d0612c157949836))

## [0.3.0](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.2.1...v0.3.0) (2026-09-27)

### ⚠ BREAKING CHANGES

* **core-transports:** HEGEMONY_SMTP_PORT, HEGEMONY_SMTP_USE_TLS,
HEGEMONY_SMTP_USE_STARTTLS and HEGEMONY_SMTP_FROM are no longer read.
Set the port, encryption and 'from' address on each email destination.
The DEFAULT_SMTP_*_EXPR constants are replaced by the literal
DEFAULT_SMTP_PORT, DEFAULT_SMTP_USE_TLS and DEFAULT_SMTP_USE_STARTTLS.


### Bug Fixes

* **core-transports:** stop reading HEGEMONY_SMTP_* from the worker environment ([650a4ba](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/650a4ba72ba5da167b6829b13f677456817c17fb))

## [0.2.1](https://github.com/hegemony-sh/hegemony-notification-plugins/compare/v0.2.0...v0.2.1) (2026-09-23)

### Bug Fixes

* **ci:** skip attestation while the repository is private ([#2](https://github.com/hegemony-sh/hegemony-notification-plugins/issues/2)) ([e66b59a](https://github.com/hegemony-sh/hegemony-notification-plugins/commit/e66b59abc955ca07e822cca7f3b772d1eff4c99d))

# Changelog

Generated by semantic-release on every release; do not edit by hand.
