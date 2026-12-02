import re

from django import forms
from django.db import IntegrityError, transaction
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User
from django.db.models import Count, F, Q

from .models import Campaign, CampaignCategory, CampaignUpdate, Category, UserProfile, VolunteerApplication


class SignUpForm(UserCreationForm):
    email = forms.EmailField(required=True)
    first_name = forms.CharField(max_length=150, required=True)
    last_name = forms.CharField(max_length=150, required=False)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name", "email")

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email


class CampaignForm(forms.ModelForm):
    custom_category = forms.CharField(
        required=False,
        max_length=100,
        label="Custom Category",
        widget=forms.TextInput(attrs={"placeholder": "Enter a new category name", "autocomplete": "off"}),
    )
    categories = forms.ModelMultipleChoiceField(
        queryset=Category.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Existing Categories",
    )

    class Meta:
        model = Campaign
        fields = (
            "title",
            "description",
            "donation_goal",
            "volunteer_goal",
            "location",
            "image_url",
            "start_date",
            "end_date",
            "status",
        )
        widgets = {
            "description": forms.Textarea(attrs={"rows": 5}),
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
        }

    def clean_title(self):
        return self.cleaned_data["title"].strip()

    def clean_location(self):
        return self.cleaned_data["location"].strip()

    def clean_donation_goal(self):
        donation_goal = self.cleaned_data["donation_goal"]
        if donation_goal <= 0:
            raise forms.ValidationError("The donation goal must be greater than zero.")
        return donation_goal

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        end_date = cleaned_data.get("end_date")
        if start_date and end_date and start_date > end_date:
            self.add_error("end_date", "The end date must be on or after the start date.")
        return cleaned_data

    def clean_custom_category(self):
        return " ".join(self.cleaned_data.get("custom_category", "").split())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["categories"].queryset = Category.objects.order_by("name")
        if self.instance.pk and "categories" not in self.initial:
            self.initial["categories"] = self.instance.campaign_categories.values_list("category_id", flat=True)

    def save_categories(self, campaign):
        selected = set(self.cleaned_data.get("categories", Category.objects.none()))
        custom_name = self.cleaned_data.get("custom_category", "")
        if custom_name:
            normalized_name = custom_name.casefold()
            category = next(
                (item for item in Category.objects.all() if " ".join(item.name.split()).casefold() == normalized_name),
                None,
            )
            if category is None:
                try:
                    with transaction.atomic():
                        category = Category.objects.create(name=custom_name)
                except IntegrityError:
                    category = next(
                        item for item in Category.objects.all()
                        if " ".join(item.name.split()).casefold() == normalized_name
                    )
            selected.add(category)
        CampaignCategory.objects.filter(campaign=campaign).delete()
        CampaignCategory.objects.bulk_create(
            CampaignCategory(campaign=campaign, category=category) for category in selected
        )


class CampaignUpdateForm(forms.ModelForm):
    class Meta:
        model = CampaignUpdate
        fields = ("title", "content")
        widgets = {"content": forms.Textarea(attrs={"rows": 4})}


class DonorDetailsForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField()

    class Meta:
        model = UserProfile
        fields = ("phone", "address", "profile_image")
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "profile_image": forms.ClearableFileInput(attrs={"accept": ".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"}),
        }

    def __init__(self, *args, user, **kwargs):
        self.user = user
        profile = kwargs.pop("instance", None)
        if profile is None:
            profile = getattr(user, "profile", None)
        if profile is None:
            profile = UserProfile(user=user, role=UserProfile.Role.DONOR)
        self._old_profile_image_name = profile.profile_image.name if profile.pk and profile.profile_image else ""
        kwargs["instance"] = profile
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.initial.update({
                "first_name": user.first_name,
                "last_name": user.last_name,
                "email": user.email,
            })

    def save(self, commit=True):
        profile = super().save(commit=False)
        old_image_name = self._old_profile_image_name
        profile.user = self.user
        if profile.pk is None:
            profile.role = UserProfile.Role.DONOR
        if commit:
            self.user.first_name = self.cleaned_data["first_name"].strip()
            self.user.last_name = self.cleaned_data["last_name"].strip()
            self.user.email = self.cleaned_data["email"].strip()
            self.user.save(update_fields=("first_name", "last_name", "email"))
            profile.save()
            new_image_name = profile.profile_image.name if profile.profile_image else ""
            if old_image_name and old_image_name != new_image_name:
                profile.profile_image.storage.delete(old_image_name)
        return profile

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError("Another account is already using this email address.")
        return email


class DonorProfileEditForm(DonorDetailsForm):
    first_name = forms.CharField(max_length=150, required=True, label="First Name")
    last_name = forms.CharField(max_length=150, required=True, label="Last Name")
    email = forms.EmailField(max_length=254, required=True, label="Email Address")

    class Meta(DonorDetailsForm.Meta):
        pass

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field_order = ("first_name", "last_name", "email", "phone", "address", "profile_image")
        self.fields = {name: self.fields[name] for name in field_order}
        self.fields["phone"].label = "Phone Number"
        self.fields["phone"].widget.input_type = "tel"
        self.fields["phone"].widget.attrs.update({"autocomplete": "tel"})
        self.fields["address"].label = "Address"

    def clean_phone(self):
        phone = self.cleaned_data.get("phone", "").strip()
        if phone:
            digits = re.sub(r"\D", "", phone)
            if not re.fullmatch(r"\+?[0-9().\s-]+", phone) or not 7 <= len(digits) <= 15:
                raise forms.ValidationError("Enter a valid phone number with 7 to 15 digits.")
        return phone


class VolunteerApplicationForm(forms.ModelForm):
    phone = forms.CharField(max_length=30, required=True, label="Phone Number", widget=forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}))

    class Meta:
        model = VolunteerApplication
        fields = ("campaign", "message", "skills", "availability_start_date", "availability_end_date", "document")
        widgets = {
            "message": forms.Textarea(attrs={"rows": 4}),
            "skills": forms.Textarea(attrs={"rows": 3}),
            "availability_start_date": forms.DateInput(attrs={"type": "date"}),
            "availability_end_date": forms.DateInput(attrs={"type": "date"}),
        }
        labels = {
            "message": "Message / Motivation",
            "skills": "Skills and Experience",
            "availability_start_date": "Availability Start Date",
            "availability_end_date": "Availability End Date",
            "document": "CV / Supporting Document",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["campaign"].queryset = Campaign.objects.filter(status=Campaign.Status.ACTIVE).annotate(
            approved_volunteers=Count("volunteer_applications", filter=Q(volunteer_applications__status=VolunteerApplication.Status.APPROVED))
        ).filter(Q(volunteer_goal=0) | Q(approved_volunteers__lt=F("volunteer_goal"))).order_by("end_date", "title")
        self.fields["campaign"].empty_label = "Choose a campaign"
        self.fields["document"].required = False
        self.fields["document"].widget.attrs.update({"accept": ".pdf,.doc,.docx"})

    def clean_document(self):
        document = self.cleaned_data.get("document")
        if document:
            if document.size > 5 * 1024 * 1024:
                raise forms.ValidationError("File must be 5 MB or smaller.")
            if document.name.rsplit(".", 1)[-1].lower() not in {"pdf", "doc", "docx"}:
                raise forms.ValidationError("Upload a PDF, DOC, or DOCX file.")
        return document

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get("availability_start_date")
        end_date = cleaned_data.get("availability_end_date")
        if bool(start_date) != bool(end_date):
            raise forms.ValidationError("Enter both availability dates, or leave both blank.")
        if start_date and end_date and end_date < start_date:
            self.add_error("availability_end_date", "The end date must be on or after the start date.")
        return cleaned_data

