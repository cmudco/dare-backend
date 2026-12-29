from allauth.account.urls import urlpatterns as allauth_pages
from django.urls import URLPattern
from django.views.generic import RedirectView

from config.env import DARE_FRONTEND_URL

# allauth reverses these names, but its own sign-up, sign-in and e-mail pages know
# nothing of DARE's rules. The app has its own, so every one of them leads there.
to_the_app = RedirectView.as_view(url=f"{DARE_FRONTEND_URL or ''}/login")

urlpatterns = [
    URLPattern(page.pattern, to_the_app, name=page.name) for page in allauth_pages
]
