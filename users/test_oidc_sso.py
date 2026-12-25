"""Single sign-on: who gets in, which role they get, and how tokens reach the frontend."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.contrib.auth import SESSION_KEY, get_user_model
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from config import env
from users.adapter import SocialAccountAdapter
from users.constants import RoleChoice
from users.models import AccessCodeGroup
from users.role_service import role_for_groups

User = get_user_model()

ROLE_MAP = {"admins": RoleChoice.SUPERADMIN, "leads": RoleChoice.SUPERVISOR}


def sociallogin_for(user, **claims):
    claims.setdefault("email", user.email)
    account = SocialAccount(provider="city", uid="subject-1", extra_data=claims)
    return SocialLogin(user=user, account=account)


class RoleForGroupsTests(SimpleTestCase):
    def test_highest_mapped_role_wins(self):
        self.assertEqual(
            role_for_groups(["leads", "admins", "other"], ROLE_MAP),
            RoleChoice.SUPERADMIN,
        )

    def test_no_mapped_group_is_a_plain_user(self):
        self.assertEqual(role_for_groups(["other"], ROLE_MAP), RoleChoice.USER)


class SsoCompleteTests(TestCase):
    def test_only_those_who_may_use_dare_get_a_login_code(self):
        for role, destination in (
            (RoleChoice.USER, "/sso/callback?code="),
            (RoleChoice.SB_USER, "/login?sso_error="),
        ):
            with self.subTest(role=role):
                user = User.objects.create_user(
                    email=f"{role.lower()}@city.test", platform_role=role
                )
                self.client.force_login(
                    user, backend="django.contrib.auth.backends.ModelBackend"
                )
                response = self.client.get("/users/api/sso/complete/")
                self.assertIn(destination, response.url)
                self.assertNotIn(SESSION_KEY, self.client.session)


class SignInPolicyTests(TestCase):
    def setUp(self):
        self.request = RequestFactory().get("/")
        self.adapter = SocialAccountAdapter()

    def refusal(self, sociallogin):
        with self.assertRaises(ImmediateHttpResponse) as raised:
            self.adapter.pre_social_login(self.request, sociallogin)
        return raised.exception.response.url

    @patch.object(env, "OIDC_ALLOWED_EMAIL_DOMAINS", ["city.test"])
    def test_other_email_domains_are_refused(self):
        outsider = User(email="someone@other.test")
        self.assertIn(
            "sso_error=domain_not_allowed", self.refusal(sociallogin_for(outsider))
        )

    def test_unverified_email_is_refused(self):
        newcomer = User(email="new@city.test")
        login = sociallogin_for(newcomer, email_verified=False)
        self.assertIn("sso_error=email_unverified", self.refusal(login))

    @patch("users.adapter.OIDC_AUTO_CREATE_USERS", False)
    def test_unknown_person_is_refused_when_accounts_are_not_auto_created(self):
        newcomer = User(email="new@city.test")
        self.assertIn(
            "sso_error=signup_closed", self.refusal(sociallogin_for(newcomer))
        )

    def test_deactivated_account_is_refused(self):
        user = User.objects.create_user(email="gone@city.test", is_active=False)
        self.assertIn("sso_error=account_inactive", self.refusal(sociallogin_for(user)))

    @patch.object(env, "OIDC_ROLE_MAP", ROLE_MAP)
    def test_role_follows_the_providers_groups_on_each_sign_in(self):
        user = User.objects.create_user(email="staff@city.test")

        self.adapter.pre_social_login(
            self.request, sociallogin_for(user, groups=["leads"])
        )
        user.refresh_from_db()
        self.assertEqual(user.platform_role, RoleChoice.SUPERVISOR)

        self.adapter.pre_social_login(self.request, sociallogin_for(user, groups=[]))
        user.refresh_from_db()
        self.assertEqual(user.platform_role, RoleChoice.USER)

    @patch.object(env, "OIDC_ROLE_MAP", {})
    def test_roles_stay_as_set_in_dare_without_a_role_map(self):
        user = User.objects.create_user(
            email="researcher@city.test", platform_role=RoleChoice.RESEARCHER
        )
        self.adapter.pre_social_login(
            self.request, sociallogin_for(user, groups=["leads"])
        )
        user.refresh_from_db()
        self.assertEqual(user.platform_role, RoleChoice.RESEARCHER)


@patch.object(env, "OIDC_ACCESS_CODE", "park-rangers")
class FirstSignInTests(TestCase):
    def setUp(self):
        self.request = RequestFactory().get("/")
        self.request.session = {}
        self.group = AccessCodeGroup.objects.create(
            access_code="park-rangers", max_capacity=5, initial_wallet_credit=2
        )

    def sign_in(self):
        newcomer = User(email="ranger@city.test")
        return SocialAccountAdapter().save_user(self.request, sociallogin_for(newcomer))

    def test_newcomer_takes_a_slot_and_joins_the_group(self):
        user = self.sign_in()
        self.group.refresh_from_db()
        user.refresh_from_db()
        self.assertEqual(user.access_code_group, self.group)
        self.assertEqual(self.group.current_usage, 1)
        self.assertEqual(user.wallet.balance, 2)

    def test_group_that_cannot_admit_leaves_no_account(self):
        for closed in (
            {"max_capacity": 0},
            {"expires_at": timezone.now()},
            {"is_active": False},
            {"access_code": "renamed"},
        ):
            with self.subTest(closed):
                group = AccessCodeGroup.objects.filter(pk=self.group.pk)
                open_state = group.values(*closed).get()
                group.update(**closed)
                with self.assertRaises(ImmediateHttpResponse) as raised:
                    self.sign_in()
                self.assertIn("sso_error=signup_closed", raised.exception.response.url)
                self.assertFalse(User.objects.filter(email="ranger@city.test").exists())
                self.assertFalse(SocialAccount.objects.exists())
                group.update(**open_state)


class LoginCodeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="staff@city.test")
        self.browser = APIClient()
        self.browser.force_login(self.user)
        landing = self.browser.get("/users/api/sso/complete/").url
        self.code = parse_qs(urlparse(landing).query)["code"][0]

    def redeem(self, browser):
        return browser.post("/users/api/sso/token/", {"code": self.code}, format="json")

    def test_code_buys_tokens_exactly_once(self):
        first = self.redeem(self.browser)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["user"]["email"], self.user.email)
        self.assertTrue(first.json()["access"])
        self.assertTrue(first.cookies["dare_refresh"]["httponly"])

        self.assertEqual(self.redeem(self.browser).status_code, 400)

    def test_code_works_only_in_the_browser_that_signed_in(self):
        other = self.redeem(APIClient())
        self.assertEqual(other.status_code, 400)
        self.assertNotIn("dare_refresh", other.cookies)

        self.assertEqual(self.redeem(self.browser).status_code, 200)
