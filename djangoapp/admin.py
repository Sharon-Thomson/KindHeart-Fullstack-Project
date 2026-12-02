from django.contrib import admin

from .models import (
    Campaign,
    CampaignCategory,
    CampaignUpdate,
    Category,
    Donation,
    Notification,
    Payment,
    UserProfile,
    VolunteerApplication,
)

admin.site.site_header = "KindHeart Organizer Portal"
admin.site.site_title = "KindHeart Organizer Portal"
admin.site.index_title = "Welcome to your organisation workspace"


class CampaignCategoryInline(admin.TabularInline):
    model = CampaignCategory
    extra = 1


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "phone", "created_at")
    list_filter = ("role", "created_at")
    search_fields = ("user__username", "user__email", "phone", "address")
    list_select_related = ("user",)


@admin.register(Campaign)
class CampaignAdmin(admin.ModelAdmin):
    list_display = ("title", "status", "donation_goal", "volunteer_goal", "location", "start_date", "end_date", "created_by")
    list_filter = ("status", "start_date", "end_date", "location")
    search_fields = ("title", "description", "location", "created_by__username", "created_by__email")
    list_select_related = ("created_by",)
    inlines = (CampaignCategoryInline,)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "description")
    search_fields = ("name", "description")


@admin.register(CampaignCategory)
class CampaignCategoryAdmin(admin.ModelAdmin):
    list_display = ("campaign", "category")
    list_filter = ("category",)
    search_fields = ("campaign__title", "category__name")
    list_select_related = ("campaign", "category")


@admin.register(Donation)
class DonationAdmin(admin.ModelAdmin):
    list_display = ("name", "email", "amount", "cause", "campaign", "donor", "created_at")
    list_filter = ("created_at", "cause", "campaign")
    search_fields = ("name", "email", "cause", "message", "donor__username", "donor__email", "campaign__title")
    list_select_related = ("donor", "campaign")
    date_hierarchy = "created_at"


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("transaction_reference", "donation", "payment_method", "status", "payment_date")
    list_filter = ("payment_method", "status", "payment_date")
    search_fields = ("transaction_reference", "donation__name", "donation__email", "donation__cause")
    list_select_related = ("donation",)
    date_hierarchy = "payment_date"


@admin.register(VolunteerApplication)
class VolunteerApplicationAdmin(admin.ModelAdmin):
    list_display = ("donor", "campaign", "status", "application_date")
    list_filter = ("status", "application_date", "campaign")
    search_fields = ("donor__username", "donor__email", "campaign__title", "message")
    list_select_related = ("donor", "campaign")
    date_hierarchy = "application_date"


@admin.register(CampaignUpdate)
class CampaignUpdateAdmin(admin.ModelAdmin):
    list_display = ("title", "campaign", "admin", "created_at")
    list_filter = ("created_at", "campaign")
    search_fields = ("title", "content", "campaign__title", "admin__username", "admin__email")
    list_select_related = ("campaign", "admin")
    date_hierarchy = "created_at"


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "campaign", "is_read", "created_at")
    list_filter = ("is_read", "created_at", "campaign")
    search_fields = ("title", "message", "user__username", "user__email", "campaign__title")
    list_select_related = ("user", "campaign")
    list_editable = ("is_read",)
    date_hierarchy = "created_at"
