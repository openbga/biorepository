from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    email = models.EmailField(unique=True)
    # Set only by `seed_demo --announce-accounts`, for accounts whose password it publishes.
    # db_default keeps the previous release's inserts valid while both releases run.
    credentials_locked = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Shared demonstration account: whoever signs in cannot change its password, "
        "email addresses or two-factor settings.",
    )

    class Meta(AbstractUser.Meta):
        permissions = [
            ("approve_disposal", "Can approve specimen disposal"),
            ("approve_distribution", "Can record specimen request decisions"),
        ]


class AccessToken(models.Model):
    owner = models.ForeignKey(User, on_delete=models.PROTECT, related_name="access_tokens")
    name = models.CharField(max_length=80)
    digest = models.CharField(max_length=64, unique=True, editable=False)
    created_at = models.DateTimeField(editable=False)
    expires_at = models.DateTimeField(editable=False)
    last_used_at = models.DateTimeField(null=True, editable=False)
    revoked_at = models.DateTimeField(null=True, editable=False)


class DailySummary(models.Model):
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, primary_key=True, related_name="daily_summary"
    )
    enabled = models.BooleanField(default=False)
    last_attempt_on = models.DateField(null=True)
