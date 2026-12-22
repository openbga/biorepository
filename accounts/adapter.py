from allauth.account.adapter import DefaultAccountAdapter
from django.urls import reverse


class ClosedSignupAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False

    def pre_login(self, request, user, *, signal_kwargs, **kwargs):
        # Carry just the pending link through MFA, never a serialized profile or token.
        if signal_kwargs and (login := signal_kwargs.pop("sociallogin", None)):
            signal_kwargs["institution"] = {
                "provider": login.account.provider,
                "issuer": login.provider.app.settings["issuer"],
                "client_id": login.provider.app.client_id,
                "uid": login.account.uid,
                "link_id": login.account.pk,
                "email": login.email_addresses[0].email,
            }
        return super().pre_login(request, user, signal_kwargs=signal_kwargs, **kwargs)

    def get_login_stages(self):
        return [*super().get_login_stages(), "accounts.oidc.LinkInstitution"]

    def get_password_change_redirect_url(self, request):
        # The Password page shows the new state; the change itself opens in the form dialog.
        return reverse("account_password")

    def send_password_reset_mail(self, user, email, context):
        # A shared demonstration account keeps its published password (accounts.middleware).
        # The page answers as for any address, so it does not reveal which accounts are shared.
        if user.credentials_locked:
            return
        super().send_password_reset_mail(user, email, context)
