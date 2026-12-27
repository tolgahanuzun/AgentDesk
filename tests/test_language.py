from django.conf import settings
from django.test import SimpleTestCase


class LanguageTests(SimpleTestCase):
    def test_default_ignores_browser_language_and_invalid_cookie(self):
        for value in ("", "de"):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = value
            page = self.client.get("/login/", HTTP_ACCEPT_LANGUAGE="tr-TR,tr")
            self.assertContains(page, '<html lang="en">')
            self.assertContains(page, "Sign in")

    def test_cookie_controls_templates_javascript_and_errors(self):
        for code in ("tr", "en"):
            response = self.client.post("/i18n/language/", {"language": code, "next": "/agents/"})
            self.assertRedirects(response, "/agents/", fetch_redirect_response=False)
            self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, code)
            page = self.client.get("/login/")
            self.assertContains(page, f'<html lang="{code}">')
            catalog = self.client.get("/i18n/js/").content.decode()
            self.assertEqual("Bekliyor" in catalog, code == "tr")
            error = self.client.get("/api/v1/state/")
            self.assertEqual(error.status_code, 401)
            self.assertEqual(error.json()["error"] == "Please sign in.", code == "en")
