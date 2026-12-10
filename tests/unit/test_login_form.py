"""Login form handling: field names and target are read from the served page."""

from urllib.parse import parse_qs

import pytest
import responses

from calendar_sync.spielerplus import ParseError, parser
from calendar_sync.spielerplus.client import EVENTS_URL, LOGIN_URL, SpielerPlusClient
from calendar_sync.spielerplus.exceptions import AuthenticationError


def test_parse_login_form_old_field_names(load_fixture):
    form = parser.parse_login_form(load_fixture("login_page.html"))
    assert form.username_field == "LoginForm[email]"
    assert form.password_field == "LoginForm[password]"
    assert form.hidden_fields == {"_csrf": "test-csrf-token-abc123"}
    assert form.action == "/site/login"


def test_parse_login_form_current_field_names(load_fixture):
    html = load_fixture("login_page_username_password.html")
    form = parser.parse_login_form(html)
    assert form.username_field == "username"
    assert form.password_field == "password"
    assert form.hidden_fields == {"_csrf": "test-csrf-token-xyz789"}
    assert form.action == "/site/login"
    assert parser.requires_login(html) is True


def test_parse_login_form_keeps_extra_hidden_fields():
    html = (
        '<form id="login-form" action="/x"><input type="hidden" name="_csrf" value="t">'
        '<input type="hidden" name="captcha" value="c"><input type="email" name="u">'
        '<input type="password" name="p"></form>'
    )
    assert parser.parse_login_form(html).hidden_fields == {"_csrf": "t", "captcha": "c"}


@pytest.mark.parametrize(
    "html",
    [
        "<form><input type='hidden' name='_csrf' value='t'><input type='text' name='u'></form>",  # no password
        "<form id='login-form'><input type='email' name='u'><input type='password' name='p'></form>",  # no csrf
        "<form id='login-form'><input type='hidden' name='_csrf' value='t'><input type='password' name='p'></form>",  # no user
    ],
)
def test_parse_login_form_raises_when_the_form_is_unusable(html):
    with pytest.raises(ParseError):
        parser.parse_login_form(html)


@responses.activate
def test_login_uses_the_field_names_of_the_served_form(load_fixture):
    responses.add(responses.GET, EVENTS_URL, body=load_fixture("login_page_username_password.html"))
    responses.add(responses.POST, LOGIN_URL, body=load_fixture("events_page.html"))

    SpielerPlusClient().login("me@example.com", "hunter2")

    form = parse_qs(responses.calls[1].request.body)
    assert form == {
        "_csrf": ["test-csrf-token-xyz789"],
        "username": ["me@example.com"],
        "password": ["hunter2"],
    }


@responses.activate
def test_login_rejected_with_the_current_form_raises(load_fixture):
    page = load_fixture("login_page_username_password.html")
    responses.add(responses.GET, EVENTS_URL, body=page)
    responses.add(responses.POST, LOGIN_URL, body=page)

    with pytest.raises(AuthenticationError):
        SpielerPlusClient().login("me@example.com", "wrong-password")


@responses.activate
def test_login_posts_to_the_form_action_relative_to_the_page(load_fixture):
    page = load_fixture("login_page_username_password.html").replace(
        'action="/site/login"', 'action="/de/site/login?x=1"'
    )
    responses.add(responses.GET, EVENTS_URL, body=page)
    responses.add(responses.POST, "https://www.spielerplus.de/de/site/login", body=load_fixture("events_page.html"))

    SpielerPlusClient().login("me@example.com", "hunter2")

    assert responses.calls[1].request.url == "https://www.spielerplus.de/de/site/login?x=1"
