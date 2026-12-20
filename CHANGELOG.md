# Changelog

## [0.2.0-beta.1](https://github.com/kevintong116/ha-timotion-desk/compare/v0.1.0...v0.2.0-beta.1) (2026-12-20)


### Features

* enable desk reset button and add protocol 2 collision sensitivity control ([#9](https://github.com/kevintong116/ha-timotion-desk/pull/9)) ([55a302e](https://github.com/kevintong116/ha-timotion-desk/commit/55a302e))


## [0.1.0](https://github.com/kevintong116/ha-timotion-desk/releases/tag/v0.1.0) (2026-12-17)


### Features

* add support for TWD1 protocol 2 ([#1](https://github.com/kevintong116/ha-timotion-desk/pull/1)) ([f5984fa](https://github.com/kevintong116/ha-timotion-desk/commit/f5984fa))
* add cover entity (`mdi:desk`, open/close/stop/set_position) ([#3](https://github.com/kevintong116/ha-timotion-desk/pull/3)) ([e495da5](https://github.com/kevintong116/ha-timotion-desk/commit/e495da5))
* add protocol 2 diagnostic sensors (collision sensitivity, error, memories 1–4, handset pressing, upper/lower limit reached) ([#4](https://github.com/kevintong116/ha-timotion-desk/pull/4)) ([6577a15](https://github.com/kevintong116/ha-timotion-desk/commit/6577a15))
* stop HA moves when handset button is pressed ([#6](https://github.com/kevintong116/ha-timotion-desk/pull/6)) ([501378c](https://github.com/kevintong116/ha-timotion-desk/commit/501378c))
* expand effective height bounds on limit overshoot and sync limit changes ([#7](https://github.com/kevintong116/ha-timotion-desk/pull/7)) ([3838895](https://github.com/kevintong116/ha-timotion-desk/commit/3838895))


### Bug Fixes

* reliably auto-reconnect after reload or transient disconnect ([#2](https://github.com/kevintong116/ha-timotion-desk/pull/2)) ([dc54409](https://github.com/kevintong116/ha-timotion-desk/commit/dc54409))


### Code Refactoring & Maintenance

* remove redundant stop button ([#5](https://github.com/kevintong116/ha-timotion-desk/pull/5)) ([1543797](https://github.com/kevintong116/ha-timotion-desk/commit/1543797))
* update manifest owner and repository links ([#8](https://github.com/kevintong116/ha-timotion-desk/pull/8)) ([9acfa38](https://github.com/kevintong116/ha-timotion-desk/commit/9acfa38))

