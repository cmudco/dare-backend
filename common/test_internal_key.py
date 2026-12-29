from django.test import TestCase, override_settings
from rest_framework.test import APIClient

INTERNAL_URLS = (
    "/users/api/internal/set-role/",
    "/users/api/internal/voice-access-codes/",
    "/api/internal/upload/",
)


class InternalKeyTests(TestCase):
    def post(self, url, key):
        return APIClient().post(url, {}, format="multipart", HTTP_X_INTERNAL_KEY=key)

    @override_settings(DARE_INTERNAL_KEY="shared-secret")
    def test_only_the_shared_key_opens_an_internal_endpoint(self):
        for url in INTERNAL_URLS:
            with self.subTest(url):
                self.assertEqual(self.post(url, "wrong").status_code, 403)
                self.assertEqual(self.post(url, "shared-secret").status_code, 400)

    @override_settings(DARE_INTERNAL_KEY="")
    def test_an_empty_key_opens_nothing(self):
        for url in INTERNAL_URLS:
            with self.subTest(url):
                self.assertEqual(self.post(url, "").status_code, 403)
