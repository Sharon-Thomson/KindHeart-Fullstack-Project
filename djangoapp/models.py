from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.core.exceptions import ValidationError


MAX_PROFILE_IMAGE_SIZE = 5 * 1024 * 1024


def validate_profile_image(upload):
    if upload.size > MAX_PROFILE_IMAGE_SIZE:
        raise ValidationError("Profile images must be 5 MB or smaller.")
    allowed_formats = {"JPEG", "PNG", "WEBP"}
    try:
        from PIL import Image
        image = Image.open(upload)
        image.verify()
        if image.format not in allowed_formats:
            raise ValidationError("Upload a JPG, JPEG, PNG, or WEBP image.")
    except ValidationError:
        raise
    except Exception:
        raise ValidationError("Upload a valid JPG, JPEG, PNG, or WEBP image.")
    finally:
        if hasattr(upload, "seek"):
            upload.seek(0)


class UserProfile(models.Model):
    class Role(models.TextChoices):
        DONOR = "DONOR", "Donor"
        ADMIN = "ADMIN", "Admin"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.DONOR)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    profile_image = models.ImageField(upload_to="profile_images/", blank=True, null=True, validators=[validate_profile_image])
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} profile"


class Campaign(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        ACTIVE = "ACTIVE", "Active"
        COMPLETED = "COMPLETED", "Completed"
        CANCELLED = "CANCELLED", "Cancelled"

    title = models.CharField(max_length=200)
    description = models.TextField()
    donation_goal = models.DecimalField(max_digits=12, decimal_places=2)
    volunteer_goal = models.PositiveIntegerField(default=0)
    location = models.CharField(max_length=255)
    image_url = models.URLField(blank=True)
    start_date = models.DateField()
    end_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_campaigns")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(donation_goal__gt=0), name="campaign_goal_positive"),
            models.CheckConstraint(condition=Q(start_date__lte=F("end_date")), name="campaign_dates_valid"),
        ]

    def __str__(self):
        return self.title


class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)

    def __str__(self):
        return self.name


class CampaignCategory(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="campaign_categories")
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="campaign_categories")

    class Meta:
        constraints = [models.UniqueConstraint(fields=("campaign", "category"), name="unique_campaign_category")]

    def __str__(self):
        return f"{self.campaign}: {self.category}"


class Donation(models.Model):
    # Legacy fields are retained so existing rows and integrations keep working.
    name = models.CharField(max_length=100)
    email = models.EmailField()
    cause = models.CharField(max_length=100)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Nullable to preserve legacy donations that predate accounts and campaigns.
    donor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="donations")
    campaign = models.ForeignKey(Campaign, on_delete=models.SET_NULL, null=True, blank=True, related_name="donations")

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="donation_amount_positive")]

    def __str__(self):
        return self.name


class Payment(models.Model):
    class Method(models.TextChoices):
        CARD = "CARD", "Card"
        BANK = "BANK", "Bank transfer"
        WALLET = "WALLET", "Wallet"
        CASH = "CASH", "Cash"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"
        REFUNDED = "REFUNDED", "Refunded"

    donation = models.OneToOneField(Donation, on_delete=models.CASCADE, related_name="payment")
    payment_method = models.CharField(max_length=10, choices=Method.choices, default=Method.CARD)
    transaction_reference = models.CharField(max_length=100, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    payment_date = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.transaction_reference


class VolunteerApplication(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"

    donor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="volunteer_applications")
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="volunteer_applications")
    application_date = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    message = models.TextField(blank=True)
    skills = models.TextField(blank=True)
    availability = models.CharField(max_length=200, blank=True)
    availability_start_date = models.DateField(null=True, blank=True)
    availability_end_date = models.DateField(null=True, blank=True)
    document = models.FileField(upload_to="volunteer_documents/", blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("donor", "campaign"),
                name="unique_volunteer_application_donor_campaign",
            ),
        ]

    def __str__(self):
        return f"{self.donor} — {self.campaign}"


class CampaignUpdate(models.Model):
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="updates")
    admin = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="campaign_updates")
    title = models.CharField(max_length=200)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title


class CampaignUpdateRead(models.Model):
    campaign_update = models.ForeignKey(CampaignUpdate, on_delete=models.CASCADE, related_name="read_receipts")
    donor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="read_campaign_updates")
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("campaign_update", "donor"), name="unique_campaign_update_read_donor"),
        ]


class Notification(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    campaign = models.ForeignKey(Campaign, on_delete=models.SET_NULL, null=True, blank=True, related_name="notifications")
    title = models.CharField(max_length=200)
    message = models.TextField()
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title
