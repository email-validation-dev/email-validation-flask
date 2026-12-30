# email-validation.org for Flask

A Flask extension, a WTForms validator and a check for JSON views that ask the
[email-validation.org](https://email-validation.org/) API whether an email address can receive mail. An address with a
status you chose to stop (`invalid` and `disposable` by default) fails the form field with a clear message, or gets
a 422 JSON answer from your view. **If our API is slow, down, out of credits or rate limited, the request goes on**
(fail open). One client per app, through the official Python SDK (`email-validation-sdk`).

```python
class SignupForm(FlaskForm):
    email = EmailField("Email", validators=[DataRequired(), Deliverable()])
```

Flask 3.1.3 or newer on Werkzeug 3.1.9 or newer (WTForms 3 for the validator), Python 3.11 or newer. Flask 2.3.3 still
works too.

**Have an older Flask or Werkzeug? Update them first: `python -m pip install --upgrade flask werkzeug` (or, to stay on
Flask 2.3, `"flask~=2.3.3" "werkzeug~=3.1.9"`).**
Otherwise pip moves them to their newest versions, maybe a new major one, when it installs this package. Older Flask
versions have a [published weakness](https://github.com/pallets/flask/security/advisories/GHSA-m2qf-hxjv-5gpq) of high
severity, in Flask itself and not in this package. Older Werkzeug versions have
[one](https://github.com/pallets/werkzeug/security/advisories/GHSA-2g68-c3qc-8985) too. **Flask 3 (3.1 today) is the
version that still gets fixes, Flask 2.3 gets no more: please plan the move to Flask 3.1.3 or later.**

**Tested with:** Flask 3.1.3, Werkzeug 3.1.9, WTForms 3.3.2 and Flask-WTF 1.3.0, on CPython 3.15; the
same tests passed once with Flask 2.3.3 on the same Werkzeug. Setup guide:
https://email-validation.org/docs/guides/flask/. Not yet tried
in a real production app.

**Platform docs read on 2026-11-18** (Flask's own: [Changes](https://flask.palletsprojects.com/en/stable/changes/),
[Quickstart](https://flask.palletsprojects.com/en/stable/quickstart/), [Development
server](https://flask.palletsprojects.com/en/stable/server/),
[Installation](https://flask.palletsprojects.com/en/stable/installation/), [async and
await](https://flask.palletsprojects.com/en/stable/async-await/); Flask-WTF's
[Quickstart](https://flask-wtf.readthedocs.io/en/latest/quickstart/); WTForms'
[Fields](https://wtforms.readthedocs.io/en/3.2.x/fields/) and
[Changes](https://wtforms.readthedocs.io/en/stable/changes/); pip's
[wheel](https://pip.pypa.io/en/stable/cli/pip_wheel/) and [install](https://pip.pypa.io/en/stable/cli/pip_install/)):
Flask 3.1.3 is the latest (the one tested here); `flask --app app run --port 5001` (macOS uses port 5000 for AirPlay
Receiver), `@app.post`, the `async` extra and Flask-WTF's `validate_on_submit()` are as used below. Where
they differ: WTForms 3.3.0 dropped Python 3.10 (this package needs 3.11 or newer anyway; 3.3.2 was tested, on Python
3.15).

## Quick start

1. Create an API key on the [API keys page](https://email-validation.org/app/api-keys/) (the default permission
   **Validate addresses** is enough; a daily credit cap is wise).
2. Install it with its WTForms extra, in your project's environment:

   ```bash
   python -m pip install "email-validation-flask[wtforms]"
   ```

   pip installs Flask, WTForms and the SDK from PyPI.

3. `app.py`:

   ```python
   from flask import Flask, request
   from wtforms import EmailField, Form
   from wtforms.validators import DataRequired

   from email_validation_flask import EmailValidation, check_email
   from email_validation_flask.forms import Deliverable

   app = Flask(__name__)
   ev = EmailValidation(app, stop_on_remove=True)  # the key from the EV_API_KEY environment variable


   @app.post("/signup")
   def signup():
       check = check_email()  # the "email" field of the JSON body; 422 for invalid and disposable
       return {"created": True, "status": check.status}, 201


   class NewsletterForm(Form):
       email = EmailField("Email", validators=[DataRequired(), Deliverable()])


   @app.post("/newsletter")
   def newsletter():
       form = NewsletterForm(request.form)
       if not form.validate():
           return {"errors": form.errors}, 400  # a real app renders form.email.errors in its template
       return {"subscribed": True}
   ```

4. Start it with your key in the environment (never in code): `EV_API_KEY=… flask --app app run --port 8000`
   (port 5000, Flask's default, is taken by AirPlay on recent macOS).

Try it with the free test addresses (they cost no credit and contact no mail server):

```bash
curl -s localhost:8000/signup -H 'content-type: application/json' -d '{"email":"accepted@sandbox.email-validation.org"}'
# {"created":true,"status":"valid"}
curl -s localhost:8000/signup -H 'content-type: application/json' -d '{"email":"no_mailbox@sandbox.email-validation.org"}'
# {"detail":[{"type":"email_invalid","loc":["body","email"],"msg":"This address cannot receive email. Please check it for typos.","ctx":{"status":"invalid","did_you_mean":null}}]}
curl -s localhost:8000/signup -H 'content-type: application/json' -d '{"email":"disposable@sandbox.email-validation.org"}'
# {"detail":[{"type":"email_disposable","loc":["body","email"],"msg":"Please use a permanent email address, not a disposable one.","ctx":{"status":"disposable","did_you_mean":null}}]}
curl -s localhost:8000/newsletter -d 'email=disposable@sandbox.email-validation.org'
# {"errors":{"email":["Please use a permanent email address, not a disposable one."]}}
curl -s localhost:8000/newsletter -d 'email=catch_all@sandbox.email-validation.org'
# {"subscribed":true}
```

The second and third answer with HTTP 422, and the rest of the view does not run. The quickstart's views send no mail.
On a view that mails the address (a welcome, a verification, a newsletter confirmation), send it only the refused test
addresses: one that passes reaches the view, and its mail would go to a domain that receives no mail.

## Three pieces, one check per request

- **`EmailValidation(app)`** (or `ev = EmailValidation()` and `ev.init_app(app)` in an app factory) gives each app
  its own client and rules, from its arguments and the app's `EMAIL_VALIDATION_*` config. Nothing else to set up:
  blueprints use their app's.
- **`Deliverable()`** (`email_validation_flask.forms`; WTForms or Flask-WTF) on an email field. Put it last in the
  field's validators: it sends nothing when an earlier validator of the field already refused the value, when the
  form's CSRF token is missing or wrong, when the field is empty (`DataRequired` or `Optional` decides that) or when
  the value is not shaped like an address (it fails with "Please enter a valid email address."). A stopped status
  fails the field with its sentence (`MESSAGES`). After validation, `getattr(form.email, "email_check", None)` is
  the field's `EmailCheck` (`None` when nothing was checked, and absent when an earlier `DataRequired` ended the
  field's validation).
  `Deliverable(stop_statuses=[…], messages={…})` replaces the app's for one field. WTForms validates fields one by
  one, so other fields' errors do not stop the check.
- **`check_email()`** in a view (JSON APIs). It reads the `email` field of a JSON object body or a form, returns an
  `EmailCheck`, and answers 422 itself for a stopped status (the rest of the view does not run).

Use the validator and `check_email()` on one request, or the same address in two fields, and the address is checked
and charged once: each request keeps the answer for each address (in its WSGI environ). Each new request is checked
again (there is no cache across requests).

### In an `async def` view

Flask runs an `async def` view (with Flask's `async` extra) in a new event loop on a helper thread (asgiref) while
the request's thread waits. Call `check_email()` and `form.validate()` there exactly as in a plain view, **without
`await`**: the check is a plain blocking call with the SDK's synchronous client, so it holds that one view's loop for
up to `timeout` seconds and no other request. The request's answers still carry over (asgiref copies the context),
so it is still one check per address per request. There is no async variant: for an app that is async through and
through, use the FastAPI package (https://email-validation.org/docs/guides/fastapi/).

### With Flask-WTF

`Deliverable()` works on a `FlaskForm` like any WTForms validator. WTForms checks the CSRF token after the declared
fields, so `Deliverable()` checks it first itself: a post with a missing or wrong token is refused by Flask-WTF as
usual and costs no check (WTForms' own CSRF the same).

```python
from flask_wtf import FlaskForm
from wtforms import EmailField
from wtforms.validators import DataRequired

from email_validation_flask.forms import Deliverable


class SignupForm(FlaskForm):
    email = EmailField("Email", validators=[DataRequired(), Deliverable()])

# in the view: if form.validate_on_submit(): …  else the template shows form.email.errors
```

## Options

All optional: `EmailValidation(app=None, …)`, each overridden per app by its `app.config` key (a key set to `None`
counts as unset). A mistake raises a `TypeError` or `ValueError` when it is made (at import or in `init_app`),
never on a request.

| Option | Config key | Default | |
|---|---|---|---|
| `api_key` | `EMAIL_VALIDATION_API_KEY` | the `EV_API_KEY` environment variable, read at the first check | your API key |
| `base_url` | `EMAIL_VALIDATION_BASE_URL` | `EV_BASE_URL`, else `https://api.email-validation.org` | `https://api-eu.email-validation.org` (`email_validation.EU_BASE_URL`) for EU data residency, the same key. Only our two hosts (plain `http://` only to `localhost`, `127.0.0.1` or `[::1]`, for a local stand-in): the key is never sent anywhere else. Set but empty is refused: leave it unset for the default. |
| `stop_statuses` | `EMAIL_VALIDATION_STOP_STATUSES` | `["invalid", "disposable"]` | the statuses that refuse, from `valid`, `invalid`, `catch_all`, `unknown`, `disposable`; `[]` refuses nothing |
| `stop_on_remove` | `EMAIL_VALIDATION_STOP_ON_REMOVE` | `False` | `True`, as in the quickstart, also refuses every result with the action `remove`, whatever its status and whatever `stop_statuses` says: a known spam trap or complainer is `valid` with `remove`. An `unknown` result is never refused by it |
| `fail_open` | `EMAIL_VALIDATION_FAIL_OPEN` | `True` | a check that cannot be made lets the request go on; `False` answers 503 `email_unavailable` from `check_email()` (with `Retry-After` when our API gave one) and fails the field with "We could not check this address right now." |
| `check_timeout` | `EMAIL_VALIDATION_CHECK_TIMEOUT` | `5` | seconds our API may spend on the check (5 to 15; a slower check comes back `unknown`, reason `timeout`, free) |
| `timeout` | `EMAIL_VALIDATION_TIMEOUT` | `check_timeout` + 3 | seconds the app waits for our answer |
| `messages` | `EMAIL_VALIDATION_MESSAGES` | `MESSAGES` | replaces a refusal's sentence: `{"invalid": "…", "disposable": "…", "catch_all", "unknown", "valid", "unavailable", "missing", "not_an_address"}` |
| `transport` | | the SDK's `HttpxTransport` | the SDK's synchronous transport (a proxy, or a test's stub); one you pass is yours to close: `ev.close(app)` leaves it open |
| `logger` | | `logging.getLogger("email_validation_flask")` | where the one-line warnings go |

`check_email(field="email", *, email=…, stop_statuses=None, stop_on_remove=None, missing="next", malformed="refuse")`:

| Option | Default | |
|---|---|---|
| `field` | `"email"` | the field of a JSON object body or a form (`application/x-www-form-urlencoded`, `multipart/form-data`) |
| `email` | read from the request | a value from anywhere else: `check_email(email=request.args.get("email"))`; the refusal's `loc` is then `["email"]` (the `field` name) |
| `stop_statuses` | the app's | the statuses this call refuses |
| `stop_on_remove` | the app's | whether this call also refuses every address with the action `remove` |
| `missing` | `"next"` | no address (absent, `null` or blank): `"next"` returns an unchecked `EmailCheck` for your view to answer; `"refuse"` answers 422 `email_missing` |
| `malformed` | `"refuse"` | a value that is there but is not an address (a list, a number, two form values, a JSON body that is not an object, longer than 254 characters, not `x@y`): `"refuse"` answers 422 `email_not_an_address`; `"next"` returns an unchecked `EmailCheck` |

`Deliverable(stop_statuses=None, messages=None, stop_on_remove=None)`: the field's own rules and sentences, over the
app's.

## What the request gets back

| Our status | Default | With your `stop_statuses` |
|---|---|---|
| `valid` | goes on; with `stop_on_remove=True` refused when its action is `remove` (422 `email_refused`, `ctx.status` null) | refused (`email_valid`) if you listed it |
| `invalid` | refused: 422 `email_invalid`, or the field fails | goes on if you left it out |
| `disposable` | refused: 422 `email_disposable`, or the field fails | goes on if you left it out |
| `catch_all` | goes on | refused (`email_catch_all`) if you listed it |
| `unknown` | goes on | refused (`email_unknown`) if you listed it, except reasons `timeout` and `internal_error` (our side could not finish), which never refuse |
| no answer (timeout, network, 429, 503, no credits, bad key …) | goes on (fail open) | 503 `email_unavailable` (the field fails) with `fail_open=False` |

`check_email()`'s refusal is an `EmailRefused`, a Werkzeug `HTTPException` (422) that Flask answers as JSON:

```json
{"detail": [{"type": "email_invalid", "loc": ["body", "email"], "msg": "This address cannot receive email. Please check it for typos.", "ctx": {"status": "invalid", "did_you_mean": null}}]}
```

`ctx.did_you_mean` is the API's suggested correction of a likely typo, or `null`. The sentences (`MESSAGES`) never
show our API's own error text. Your own shape: `@app.errorhandler(EmailRefused)` and `error.errors()`. **An error
handler your app already has comes first**: Flask hands the refusal to a handler for `422`, `UnprocessableEntity` or
`HTTPException` (and the 503 to one for `503` or `HTTPException`) instead of answering this JSON; read
`error.errors()` (or `error.data["detail"]`, as webargs-style handlers do) there. A check that could not be made with
`fail_open=False` is an `EmailUnavailable` (503, the same JSON shape with type `email_unavailable` and no `ctx`). The
same shape as the FastAPI package's.

The `EmailCheck`:

```python
check.checked      # our API answered with a result
check.stopped      # always False from check_email(): a refused address never returns
check.status       # "valid", "catch_all", … or None
check.result       # the API's result as it sent it (status, reason, action, did_you_mean, …), or None
check.not_checked  # None, or NotChecked(why, code, http_status, request_id, retry_after)
```

`not_checked.why` is `missing` or `not_an_address` (nothing to check), `no_api_key`, `timeout`, `network_error`,
`rate_limited` (429 or 503 answers our API asks to retry), `api_error` (any other error answer; `code` is ours:
`insufficient_credits`, `unauthorized`, `forbidden`, `key_daily_cap`, …), `unexpected_response` (a redirect, or an
answer that is not a result) or `internal_error`.

## What it does

- **One attempt, never retried.** `POST /v1/validate` with `{"email": …, "timeout": 5}` (the address trimmed,
  nothing else of the request), `Authorization: Bearer <key>`, `User-Agent: email-validation-flask/1.2.0
  (email-validation-python/<SDK version>)`, redirects never followed. A check is never retried: it may already have
  been charged, and the person is waiting.
- **One client per app.** Built at the first check and kept for every request and thread (its connections are
  reused). A server that forks worker processes gets one per process: a client is never shared across a fork. WSGI
  has no shutdown hook, so the client lives as long as the process; `ev.close(app)` closes it (a script, a test),
  and the next check builds a new one.
- **Fail open.** Every failure that is not about the address lets the request go on and logs one warning line on the
  `email_validation_flask` logger: the reason, our error code, the HTTP status and the request id.
- **Never logged.** No log line, error text or `repr` holds the address or the key. `EmailCheck.result` holds the
  address (it is the API's result): it is yours, so do not log it whole if your logs must not hold addresses.
- **Content type.** A JSON object is read under every content type, as `get_json(force=True)` does, when
  its field may hold an address; so a body that is no multipart form is read whole into memory first.
- **Cost.** Each completed check costs one credit; `unknown` results, malformed addresses and the test addresses on
  `sandbox.email-validation.org` are free.

## Licence

Licence: MIT (see `LICENSE`).

Copyright Email Validation LLC.
