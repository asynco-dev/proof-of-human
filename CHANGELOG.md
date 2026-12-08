# Proof of Human / Telegram Captcha Bot

## [1.0.0-beta] - 2026-12-08

### Added
- Comprehensive error notifications for all message deletion failures
- User analytics for premium users (bot detection)
- Support for multiple captchas per user with `captcha_id` primary key

### Changed
- Improved captcha handling with proper error messages
- Simplified error handling - no more special cases for deletion errors
- Docker configuration update

### Fixed
- Wrong answer handling to show proper error message
- Duplicate captcha issues
- Cleanup reliability issues
- Orphaned message handling when database operations fail
- Service message filtering (join/leave/pin messages now ignored in verification)

### Removed
- User rating check on captcha verification
