# Changelog

## [1.2.1] - 2027-01-01

- The instructions in the download now install the package from PyPI. No change in the code. Please update to
  1.2.1.

## [1.2.0] - 2026-12-29

- `stop_on_remove`: also refuses every address whose result has the action `remove`, whatever its status and whatever
  `stop_statuses` says. A known spam trap or complainer is `valid` with the action `remove`; the person gets the type
  `email_refused` and a neutral sentence. An `unknown` result is never refused by it. It is off unless you set it, so
  an update alone refuses nobody else. To turn it on: `EmailValidation(app, stop_on_remove=True)`, as the quick start
  now does, or `EMAIL_VALIDATION_STOP_ON_REMOVE = True`; `Deliverable()` and `check_email()` take it too.

## [1.1.7] - 2026-12-24

- Security fixes. Please update to 1.1.7.

## [1.1.6] - 2026-12-23

- Security fixes. Please update to 1.1.6.

## [1.1.5] - 2026-12-23

- Security fixes. Please update to 1.1.5.

## [1.1.3] - 2026-12-22

- Security fixes. Please update to 1.1.3.

## [1.1.2] - 2026-12-22

If you have a version before 1.1.2, replace it now: it is a file you downloaded, so it does not update by itself.

### Security

- Security fixes. Please update to 1.1.2.

## [1.1.1] - 2026-12-22

### Security

- Security fixes. Please update to 1.1.1.

### Changed

- Needs Flask 2.3.2 or later (was 2.3) and Werkzeug 3.0.6 or later. On an older one, first run `python -m pip install
  --upgrade flask werkzeug` (or, to stay on Flask 2.3, `"flask~=2.3.2" "werkzeug~=3.0.6"`): otherwise pip moves them
  to their newest versions, maybe a new major one, when it installs this package. This package's code is unchanged.

## [1.1.0] - 2026-12-16

### Changed

- An endpoint that is set but empty or blank (`base_url=`, `EMAIL_VALIDATION_BASE_URL` or `EV_BASE_URL`) is now
  refused: the app does not start (`ValueError`). Before, it silently meant the US endpoint, so a setup for EU data
  residency whose setting came through empty sent its addresses to the US. Not setting it still means the US endpoint.
  If your setup passes an empty value, unset it or give an endpoint.

## [1.0.0] - 2026-12-15

- `EmailValidation(app)` / `init_app(app)`: one client and rule set per app (through `email-validation-sdk`'s
  synchronous client), from its arguments and the app's `EMAIL_VALIDATION_*` config; a new client in each forked
  worker process; `close(app)`.
- `Deliverable()` (`email_validation_flask.forms`, the `wtforms` extra): a WTForms validator for plain WTForms and
  Flask-WTF forms that fails the field for a stopped status.
- `check_email()`: checks the address of a JSON or form body (or any value) in a view and returns an `EmailCheck`,
  or answers 422 in a documented JSON shape.
- Refuses `invalid` and `disposable` by default; fails open with a short timeout and one attempt; each address is
  checked once per request; nothing logged but codes and request ids.
- Key echo: no 12-character run of the API key reaches a log, an `EmailCheck`, a 422 answer or an error, even when
  a broken or hostile proxy in front of our API quotes the key back. The error code and request id pass only in our
  shape and only without such a run; a reason that quotes the key, or is off-shape, is kept as None.
