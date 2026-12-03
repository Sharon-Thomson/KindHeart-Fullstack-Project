from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from urllib.parse import quote, urlsplit
from uuid import uuid4

from django.contrib import messages
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.storage import default_storage
from django.http import FileResponse, JsonResponse
from django.db.models import Count, F, Q, Sum
from django.db import IntegrityError, transaction
from django.core.validators import validate_email
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.db.models.functions import TruncMonth, TruncWeek
from django.views.decorators.http import require_http_methods, require_POST

from .forms import CampaignForm, CampaignUpdateForm, DonorDetailsForm, DonorProfileEditForm, SignUpForm, VolunteerApplicationForm
from .models import (
    Campaign,
    CampaignUpdate,
    CampaignUpdateRead,
    Donation,
    Notification,
    Payment,
    UserProfile,
    VolunteerApplication,
)
from .permissions import donor_required, is_donor_account

User = get_user_model()


def collected_donations(queryset=None):
    queryset = queryset if queryset is not None else Donation.objects.all()
    return queryset.filter(Q(payment__isnull=True) | Q(payment__status=Payment.Status.COMPLETED))


def is_campaign_organiser(user):
    if not user.is_authenticated:
        return False
    if user.is_staff or user.is_superuser:
        return True
    profile = getattr(user, "profile", None)
    return profile is not None and profile.role == UserProfile.Role.ADMIN


def organiser_required(view_func):
    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        if not is_campaign_organiser(request.user):
            raise PermissionDenied
        return view_func(request, *args, **kwargs)

    return wrapped_view


def home(request):
    campaigns = _campaign_metrics(list(
        Campaign.objects.filter(status=Campaign.Status.ACTIVE)
        .order_by("-start_date", "-pk")
    ))
    for campaign in campaigns:
        location = campaign.location.strip()
        parsed_location = urlsplit(location)
        host = parsed_location.netloc.lower()
        if parsed_location.scheme in {"http", "https"} and host and (
            "google." in host or host.endswith("goo.gl")
        ):
            campaign.location_url = location
        elif location:
            campaign.location_url = (
                "https://www.google.com/maps/search/?api=1&query=" + quote(location)
            )
        else:
            campaign.location_url = ""
    return render(request, 'home.html', {"campaigns": campaigns})

def about(request):
    return render(request, 'about.html')


def signup(request):
    form = SignUpForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save()
                donor_group, _ = Group.objects.get_or_create(name='Donor')
                user.groups.add(donor_group)
                UserProfile.objects.get_or_create(
                    user=user,
                    defaults={"role": UserProfile.Role.DONOR},
                )
        except IntegrityError:
            form.add_error(None, "That username or email address is already registered. Please check your details.")
        else:
            login(request, user)
            messages.success(request, 'Your donor account is ready.')
            return redirect('home')
    return render(request, 'auth/signup.html', {'form': form})


def user_login(request):
    error = None
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            request.session['welcome_back'] = True
            if is_campaign_organiser(user):
                return redirect('admin_dashboard')
            if user.is_staff:
                return redirect('admin_dashboard')
            if is_donor_account(user):
                return redirect('profile')
            return redirect('home')
        error = 'The username or password was not recognized.'
    return render(request, 'auth/login.html', {
        'error': error,
        'session_expired': request.GET.get('session_expired') == '1',
    })


@login_required
@require_POST
def user_logout(request):
    logout(request)
    messages.success(request, 'You have been logged out.')
    return redirect('home')


def _dashboard_session_context(request, role):
    try:
        previous = parse_datetime(request.COOKIES.get("last_visit", ""))
    except (TypeError, ValueError):
        previous = None
    if previous and timezone.is_naive(previous):
        previous = timezone.make_aware(previous, timezone.get_current_timezone())
    return {
        "dashboard_role": role,
        "last_visit": previous,
        "welcome_back": bool(request.session.get("welcome_back")),
    }


def _set_last_visit_cookie(request, response):
    response.set_cookie(
        "last_visit", timezone.now().isoformat(), max_age=60 * 60 * 24 * 365,
        httponly=True, secure=not settings.DEBUG,
        samesite="Lax",
    )
    return response


@login_required
def donor_profile(request):
    if not is_donor_account(request.user) and not is_campaign_organiser(request.user):
        raise PermissionDenied
    profile, _ = UserProfile.objects.get_or_create(
        user=request.user,
        defaults={"role": UserProfile.Role.DONOR},
    )
    form = DonorProfileEditForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        user=request.user,
        instance=profile,
    )
    profile_editing = False
    if request.method == "POST":
        if request.POST.get("remove_profile_image") == "1":
            if profile.profile_image:
                profile.profile_image.delete(save=False)
                profile.profile_image = None
                profile.save(update_fields=("profile_image",))
                messages.success(request, "Your profile picture was removed.")
            else:
                messages.info(request, "You do not have a profile picture to remove.")
            return redirect("profile")
        if form.is_valid():
            form.save()
            messages.success(request, "Your profile details were saved.")
            return redirect("profile")
        messages.error(request, "Please correct the profile details below.")
        profile_editing = True

    donations = list(
        Donation.objects.filter(donor=request.user)
        .select_related("campaign", "payment")
        .order_by("-created_at", "-pk")
    )
    for donation in donations:
        try:
            payment = donation.payment
        except Payment.DoesNotExist:
            payment = None
        donation.profile_payment_status = payment.get_status_display() if payment else Payment.Status.COMPLETED.label
        donation.profile_payment_method = payment.get_payment_method_display() if payment else "Not recorded"
        donation.profile_transaction_reference = payment.transaction_reference if payment else ""

    successful_donations = collected_donations(Donation.objects.filter(donor=request.user))
    total_donated = successful_donations.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    successful_donation_count = successful_donations.count()

    applications = list(
        VolunteerApplication.objects.filter(donor=request.user)
        .select_related("campaign")
        .order_by("-application_date", "-pk")
    )
    campaign_ids = _donor_profile_campaign_ids(request.user, applications=applications)
    updates = list(CampaignUpdate.objects.filter(campaign_id__in=campaign_ids).select_related(
        "campaign", "admin"
    ).order_by("-created_at", "-pk"))
    read_update_ids = set(CampaignUpdateRead.objects.filter(
        donor=request.user, campaign_update_id__in=[update.pk for update in updates]
    ).values_list("campaign_update_id", flat=True))
    for update in updates:
        update.is_read = update.pk in read_update_ids

    notifications = list(Notification.objects.filter(user=request.user).filter(
        Q(campaign_id__in=campaign_ids) | Q(campaign__isnull=True)
    ).select_related("campaign").order_by("-created_at", "-pk"))

    donor_name = request.user.get_full_name().strip() or request.user.get_username()
    initials = "".join((request.user.first_name[:1], request.user.last_name[:1])).upper()
    if not initials:
        initials = request.user.get_username()[:2].upper()

    response = render(request, "profile.html", {
        "form": form,
        "profile_editing": profile_editing,
        "donor_name": donor_name,
        "profile_initials": initials,
        "donations": donations,
        "total_donated": total_donated,
        "successful_donation_count": successful_donation_count,
        "applications": applications,
        "campaign_updates": updates,
        "notifications": notifications,
        **_dashboard_session_context(request, "Administrator" if is_campaign_organiser(request.user) else "Donor"),
    })
    _set_last_visit_cookie(request, response)
    return response


@login_required
@donor_required
@require_POST
def mark_notification_read(request, pk):
    notification = get_object_or_404(Notification, pk=pk, user=request.user)
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=("is_read",))
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"is_read": True})
    return redirect("profile")


def _donor_profile_campaign_ids(user, applications=None):
    if applications is None:
        applications = VolunteerApplication.objects.filter(donor=user).only("campaign_id")
    campaign_ids = set(
        collected_donations(Donation.objects.filter(donor=user))
        .exclude(campaign_id__isnull=True)
        .values_list("campaign_id", flat=True)
    )
    campaign_ids.update(application.campaign_id for application in applications)
    return campaign_ids


@login_required
@donor_required
@require_POST
def mark_campaign_update_read(request, pk):
    campaign_ids = _donor_profile_campaign_ids(request.user)
    update = get_object_or_404(CampaignUpdate, pk=pk, campaign_id__in=campaign_ids)
    CampaignUpdateRead.objects.get_or_create(campaign_update=update, donor=request.user)
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"is_read": True})
    return redirect("profile")


@login_required
def admin_dashboard(request):
    if not is_campaign_organiser(request.user):
        return redirect("home")
    response = _render_organizer_dashboard(request)
    _set_last_visit_cookie(request, response)
    return response


@login_required
@organiser_required
def organizer_entry(request):
    return redirect("admin_dashboard")

def donate(request):
    campaigns = _active_donation_campaigns()
    donor_name = request.user.get_full_name().strip() or request.user.get_username() if request.user.is_authenticated else ""
    donor_email = request.user.email if request.user.is_authenticated else ""
    name_value = request.POST.get("name", "") if request.method == "POST" else donor_name
    email_value = request.POST.get("email", "") if request.method == "POST" else donor_email
    selected_campaign_id = str(request.GET.get("campaign", ""))
    selected_campaign = next((campaign for campaign in campaigns if str(campaign.pk) == selected_campaign_id), None)
    if not selected_campaign:
        selected_campaign_id = ""

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        email = request.POST.get("email", "").strip()
        selected_campaign_id = request.POST.get("campaign", "")
        campaign = next((item for item in campaigns if str(item.pk) == selected_campaign_id), None)
        selected_amount_raw = request.POST.get("amount", "").strip()
        custom_amount_raw = request.POST.get("custom_amount", "").strip()
        message = request.POST.get("message", "").strip()
        amount = None
        try:
            selected_amount = Decimal(selected_amount_raw) if selected_amount_raw else Decimal("0")
            custom_amount = Decimal(custom_amount_raw) if custom_amount_raw else Decimal("0")
            amount = selected_amount + custom_amount
            has_invalid_component = (
                (selected_amount_raw and selected_amount <= 0)
                or (custom_amount_raw and custom_amount <= 0)
                or selected_amount.as_tuple().exponent < -2
                or custom_amount.as_tuple().exponent < -2
            )
            if has_invalid_component or amount <= 0 or amount > Decimal("99999999.99"):
                amount = None
        except (InvalidOperation, ValueError):
            amount = None
        try:
            validate_email(email)
        except ValidationError:
            email = ""

        if selected_campaign_id and campaign is None:
            messages.error(request, "That campaign is no longer accepting donations. Please choose another campaign.", extra_tags="donation")
        elif not name or not email or amount is None:
            messages.error(request, "Enter your name, a valid email address, and a donation amount greater than zero.", extra_tags="donation")
        else:
            with transaction.atomic():
                donation = Donation.objects.create(
                    name=name,
                    email=email,
                    cause=campaign.title if campaign else "Where needed most",
                    amount=amount,
                    message=message,
                    campaign=campaign,
                    donor=request.user if request.user.is_authenticated else None,
                )
                Payment.objects.create(
                    donation=donation,
                    transaction_reference=f"SIM-{uuid4().hex.upper()}",
                    status=Payment.Status.COMPLETED,
                    payment_date=timezone.now(),
                )
            return redirect('profile' if request.user.is_authenticated else 'home')

        selected_campaign = campaign

    return render(request, 'donate.html', {
        "campaigns": campaigns,
        "selected_campaign": selected_campaign,
        "selected_campaign_id": selected_campaign_id,
        "has_more_campaigns": len(campaigns) > 6,
        "name_value": name_value,
        "email_value": email_value,
    })


def _active_donation_campaigns():
    campaigns = list(Campaign.objects.filter(
            status=Campaign.Status.ACTIVE,
            donation_goal__gt=0,
        ).order_by("end_date", "-start_date", "-pk"))
    campaign_ids = [campaign.pk for campaign in campaigns]
    successful_totals = {
        row["campaign_id"]: row["total"]
        for row in collected_donations(
            Donation.objects.filter(campaign_id__in=campaign_ids)
        ).values("campaign_id").annotate(total=Sum("amount"))
    }
    accepting_campaigns = []
    for campaign in campaigns:
        campaign.amount_collected = successful_totals.get(campaign.pk, Decimal("0.00"))
        campaign.progress_percent = min(
            int(campaign.amount_collected / campaign.donation_goal * 100), 100
        )
        campaign.amount_remaining = max(campaign.donation_goal - campaign.amount_collected, Decimal("0.00"))
        if campaign.amount_remaining > 0:
            accepting_campaigns.append(campaign)
    return accepting_campaigns


def volunteer(request):
    accepting_campaigns = Campaign.objects.filter(status=Campaign.Status.ACTIVE).annotate(
        approved_volunteers=Count("volunteer_applications", filter=Q(volunteer_applications__status=VolunteerApplication.Status.APPROVED))
    ).filter(Q(volunteer_goal=0) | Q(approved_volunteers__lt=F("volunteer_goal"))).order_by("end_date")
    campaigns = _campaign_metrics(list(accepting_campaigns))
    for campaign in campaigns:
        location = campaign.location.strip()
        parsed_location = urlsplit(location)
        host = parsed_location.netloc.lower()
        if parsed_location.scheme in {"http", "https"} and host and (
            "google." in host or host.endswith("goo.gl")
        ):
            campaign.location_url = location
        elif location:
            campaign.location_url = "https://www.google.com/maps/search/?api=1&query=" + quote(location)
        else:
            campaign.location_url = ""
        campaign.volunteers_needed = max(campaign.volunteer_goal - campaign.volunteer_count, 0) if campaign.volunteer_goal else 0
    selected_campaign = request.GET.get("campaign", "")
    form = VolunteerApplicationForm(
        request.POST or None, request.FILES or None,
        initial={"campaign": selected_campaign, "phone": getattr(getattr(request.user, "profile", None), "phone", "")},
    )
    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect("login")
        if not is_donor_account(request.user):
            raise PermissionDenied
        if form.is_valid():
            from django.db import IntegrityError
            try:
                with transaction.atomic():
                    application = form.save(commit=False)
                    application.donor = request.user
                    application.status = VolunteerApplication.Status.PENDING
                    application.save()
                    profile, _ = UserProfile.objects.get_or_create(user=request.user, defaults={"role": UserProfile.Role.DONOR})
                    profile.phone = form.cleaned_data["phone"]
                    profile.save(update_fields=("phone",))
            except IntegrityError:
                form.add_error("campaign", "You have already applied to this campaign.")
            else:
                messages.success(request, "Your volunteer application was submitted.", extra_tags="volunteer")
                return redirect("volunteer")
    return render(request, "volunteer.html", {"campaigns": campaigns, "form": form, "selected_campaign": selected_campaign})


@login_required
def volunteer_document(request, pk):
    if is_donor_account(request.user):
        application = get_object_or_404(VolunteerApplication, pk=pk, donor=request.user)
    elif is_campaign_organiser(request.user):
        application = get_object_or_404(VolunteerApplication, pk=pk)
    else:
        raise PermissionDenied
    if not application.document:
        raise PermissionDenied
    return FileResponse(application.document.open("rb"), as_attachment=True, filename=application.document.name.rsplit("/", 1)[-1])

@login_required
@organiser_required
def campaign_list(request):
    if request.method == "POST":
        form = CampaignForm(request.POST)
        if form.is_valid():
            campaign = form.save(commit=False)
            campaign.created_by = request.user
            campaign.save()
            form.save_categories(campaign)
            messages.success(request, f'Campaign “{campaign.title}” was created.')
            return redirect("campaign_list")
        messages.error(request, "Please correct the errors below to create the campaign.")
        return _render_campaigns_page(request, form=form)
    return _render_campaigns_page(request)


def _campaign_metrics(campaigns):
    campaign_ids = [campaign.pk for campaign in campaigns]
    donation_totals = {
        row["campaign_id"]: row["total"]
        for row in collected_donations(Donation.objects.filter(campaign_id__in=campaign_ids))
        .values("campaign_id").annotate(total=Sum("amount"))
    }
    donor_totals = {
        row["campaign_id"]: row["total"]
        for row in collected_donations(Donation.objects.filter(campaign_id__in=campaign_ids))
        .values("campaign_id").annotate(total=Count("donor_id", distinct=True))
    }
    volunteer_totals = {
        row["campaign_id"]: row["total"]
        for row in VolunteerApplication.objects.filter(
            campaign_id__in=campaign_ids, status=VolunteerApplication.Status.APPROVED
        ).values("campaign_id").annotate(total=Count("id"))
    }
    for campaign in campaigns:
        campaign.amount_collected = donation_totals.get(campaign.pk, Decimal("0.00"))
        campaign.donor_count = donor_totals.get(campaign.pk, 0)
        campaign.volunteer_count = volunteer_totals.get(campaign.pk, 0)
        campaign.progress_percent = min(
            int(campaign.amount_collected / campaign.donation_goal * 100), 100
        ) if campaign.donation_goal else 0
    return campaigns


def _donation_trend(period="monthly"):
    today = timezone.localdate()
    if period == "weekly":
        first_bucket = today - timedelta(days=today.weekday() + 7 * 7)
        buckets = [first_bucket + timedelta(days=7 * index) for index in range(8)]
        queryset = collected_donations(Donation.objects.filter(created_at__date__gte=first_bucket))
        rows = queryset.annotate(bucket=TruncWeek("created_at")).values("bucket").annotate(total=Sum("amount"))
        label_format = "%b %d"
    else:
        period = "monthly"
        year, month = today.year, today.month
        for _ in range(5):
            month -= 1
            if month == 0:
                month, year = 12, year - 1
        buckets = []
        for _ in range(6):
            buckets.append(date(year, month, 1))
            month += 1
            if month == 13:
                month, year = 1, year + 1
        queryset = collected_donations(Donation.objects.filter(created_at__date__gte=buckets[0]))
        rows = queryset.annotate(bucket=TruncMonth("created_at")).values("bucket").annotate(total=Sum("amount"))
        label_format = "%b"

    totals = {}
    for row in rows:
        value = row["bucket"]
        totals[date(value.year, value.month, value.day if period == "weekly" else 1)] = row["total"]
    values = [totals.get(bucket, Decimal("0")) for bucket in buckets]
    maximum = max(values, default=Decimal("0"))
    chart_width, left, right, top, baseline = 700, 48, 690, 24, 175
    points = []
    chart_values = []
    for index, (bucket, total) in enumerate(zip(buckets, values)):
        x = left + (right - left) * index / max(len(buckets) - 1, 1)
        y = baseline - (float(total / maximum) * (baseline - top) if maximum else 0)
        points.append(f"{x:.1f},{y:.1f}")
        chart_values.append({"x": f"{x:.1f}", "y": f"{y:.1f}", "total": total,
                             "label": bucket.strftime(label_format)})
    return {
        "period": period,
        "chart_values": chart_values,
        "chart_points": " ".join(points),
        "chart_max": maximum,
        "chart_mid": maximum / 2,
        "chart_width": chart_width,
    }


def _render_organizer_dashboard(request):
    campaigns = _campaign_metrics(list(Campaign.objects.order_by("-start_date", "title")))
    campaign_filter = request.GET.get("campaign_filter", "all")
    if campaign_filter == "ongoing":
        visible_campaigns = [campaign for campaign in campaigns if campaign.status == Campaign.Status.ACTIVE]
    elif campaign_filter == "completed":
        visible_campaigns = [campaign for campaign in campaigns if campaign.status == Campaign.Status.COMPLETED]
    else:
        campaign_filter = "all"
        visible_campaigns = campaigns

    search = request.GET.get("q", "").strip()
    if search:
        visible_campaigns = [campaign for campaign in visible_campaigns
                             if search.casefold() in campaign.title.casefold()
                             or search.casefold() in campaign.location.casefold()]

    total_donations = collected_donations().aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    ongoing_count = Campaign.objects.filter(status=Campaign.Status.ACTIVE).count()
    completed_count = Campaign.objects.filter(status=Campaign.Status.COMPLETED).count()
    pending_volunteers = VolunteerApplication.objects.filter(status=VolunteerApplication.Status.PENDING).count()

    trend = _donation_trend(request.GET.get("period", "monthly"))

    return render(request, "auth/campaign_list.html", {
        "campaigns": visible_campaigns,
        "campaign_filter": campaign_filter,
        "total_donations": total_donations,
        "ongoing_count": ongoing_count,
        "completed_count": completed_count,
        "pending_volunteers": pending_volunteers,
        "search": search,
        **_dashboard_session_context(request, "Administrator"),
        **trend,
    })


def _render_campaigns_page(request, form=None):
    all_campaigns = _campaign_metrics(list(Campaign.objects.order_by("-start_date", "title")))
    ongoing = [campaign for campaign in all_campaigns if campaign.status == Campaign.Status.ACTIVE][:4]
    campaigns = list(all_campaigns)
    search = request.GET.get("q", "").strip()
    campaign_filter = request.GET.get("campaign_filter", "all")
    if campaign_filter == "ongoing":
        campaigns = [campaign for campaign in campaigns if campaign.status == Campaign.Status.ACTIVE]
    elif campaign_filter == "completed":
        campaigns = [campaign for campaign in campaigns if campaign.status == Campaign.Status.COMPLETED]
    else:
        campaign_filter = "all"
    if search:
        campaigns = [campaign for campaign in campaigns
                     if search.casefold() in campaign.title.casefold()
                     or search.casefold() in campaign.location.casefold()]
    return render(request, "auth/campaigns_page.html", {
        "campaigns": campaigns,
        "ongoing_campaigns": ongoing,
        "campaign_filter": campaign_filter,
        "search": search,
        "form": form or CampaignForm(),
        "categories": (form or CampaignForm()).fields["categories"].queryset,
        "selected_category_ids": {str(value) for value in ((form or CampaignForm())["categories"].value() or [])},
        **_donation_trend(request.GET.get("period", "monthly")),
    })


def _campaign_form_context(form, campaign=None):
    selected = form["categories"].value() or []
    return {
        "form": form,
        "campaign": campaign,
        "categories": form.fields["categories"].queryset,
        "selected_category_ids": {str(category_id) for category_id in selected},
    }


@login_required
@organiser_required
def campaign_create(request):
    if request.method != "POST":
        return redirect("campaign_list")
    form = CampaignForm(request.POST)
    if form.is_valid():
        campaign = form.save(commit=False)
        campaign.created_by = request.user
        campaign.save()
        form.save_categories(campaign)
        messages.success(request, f"Campaign '{campaign.title}' was created.")
        return redirect("campaign_list")
    messages.error(request, "Please correct the errors below to create the campaign.")
    return _render_campaigns_page(request, form=form)

@login_required
@organiser_required
def campaign_edit(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    form = CampaignForm(request.POST or None, instance=campaign)
    if request.method == "POST":
        if form.is_valid():
            form.save()
            form.save_categories(campaign)
            messages.success(request, f'Campaign “{campaign.title}” was updated.')
            return redirect("campaign_detail", pk=campaign.pk)
        messages.error(request, "Please correct the errors below to save your changes.")
    return render(request, "auth/campaign_form.html", _campaign_form_context(form, campaign))


@login_required
@organiser_required
def campaign_detail(request, pk):
    campaign = get_object_or_404(Campaign.objects.select_related("created_by"), pk=pk)
    active_tab = request.GET.get("tab", "overview")
    if active_tab not in {"overview", "donations", "volunteers", "updates"}:
        active_tab = "overview"
    update_form = CampaignUpdateForm()
    editing_update = None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "publish_update":
            update_form = CampaignUpdateForm(request.POST)
            if update_form.is_valid():
                update = update_form.save(commit=False)
                update.campaign = campaign
                update.admin = request.user
                update.save()
                recipient_ids = set(Donation.objects.filter(
                    campaign=campaign, donor__isnull=False
                ).values_list("donor_id", flat=True))
                recipient_ids.update(VolunteerApplication.objects.filter(
                    campaign=campaign
                ).values_list("donor_id", flat=True))
                Notification.objects.bulk_create([
                    Notification(
                        user_id=user_id,
                        campaign=campaign,
                        title=f"Campaign update: {campaign.title}",
                        message=f"{update.title}: {update.content}",
                    )
                    for user_id in recipient_ids
                ])
                messages.success(request, "Your campaign update was published and notifications were sent.")
                return redirect(f"{request.path}?tab=updates")
            messages.error(request, "Please correct the update form errors.")
            active_tab = "updates"
        elif action == "edit_update":
            editing_update = get_object_or_404(CampaignUpdate, pk=request.POST.get("update_id"), campaign=campaign)
            update_form = CampaignUpdateForm(request.POST, instance=editing_update)
            if update_form.is_valid():
                update_form.save()
                messages.success(request, "The campaign update was saved.")
                return redirect(f"{request.path}?tab=updates")
            messages.error(request, "Please correct the update form errors.")
            active_tab = "updates"
        elif action == "delete_update":
            update = get_object_or_404(CampaignUpdate, pk=request.POST.get("update_id"), campaign=campaign)
            update.delete()
            messages.success(request, "The campaign update was deleted.")
            return redirect(f"{request.path}?tab=updates")

    if active_tab == "updates" and request.method == "GET" and request.GET.get("edit_update"):
        editing_update = get_object_or_404(
            CampaignUpdate, pk=request.GET["edit_update"], campaign=campaign
        )
        update_form = CampaignUpdateForm(instance=editing_update)

    context = {"campaign": campaign, "active_tab": active_tab, "update_form": update_form,
               "editing_update": editing_update}
    if active_tab == "overview":
        context["amount_collected"] = collected_donations(Donation.objects.filter(campaign=campaign)).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
        context["campaign_categories"] = campaign.campaign_categories.select_related("category")
    elif active_tab == "donations":
        context["donations"] = Donation.objects.filter(campaign=campaign).select_related("donor", "payment").order_by("-created_at")
    elif active_tab == "volunteers":
        context["applications"] = campaign.volunteer_applications.select_related("donor", "donor__profile").order_by("-application_date")
    else:
        context["updates"] = campaign.updates.select_related("admin").order_by("-created_at")
    return render(request, "auth/campaign_detail.html", context)


@login_required
@organiser_required
@require_http_methods(["GET", "POST"])
def campaign_delete(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    related_records = {
        "donations": campaign.donations.exists(),
        "volunteer_applications": campaign.volunteer_applications.exists(),
        "updates": campaign.updates.exists(),
    }
    if request.method == "POST":
        if any(related_records.values()):
            messages.error(
                request,
                "This campaign cannot be deleted while it has donations, volunteer applications, or campaign updates. Those records must be preserved.",
            )
            return redirect("campaign_delete", pk=campaign.pk)
        title = campaign.title
        campaign.delete()
        messages.success(request, f'Campaign “{title}” was deleted.')
        return redirect("campaign_list")
    return render(request, "auth/campaign_confirm_delete.html", {
        "campaign": campaign,
        "has_related_records": any(related_records.values()),
        **related_records,
    })


@login_required
@organiser_required
def volunteer_applications(request):
    applications = VolunteerApplication.objects.select_related("donor", "campaign").order_by("-application_date")
    status_filter = request.GET.get("status", "all")
    if status_filter in VolunteerApplication.Status.values:
        applications = applications.filter(status=status_filter)
    else:
        status_filter = "all"
    search = request.GET.get("q", "").strip()
    if search:
        applications = applications.filter(
            Q(donor__first_name__icontains=search)
            | Q(donor__last_name__icontains=search)
            | Q(donor__username__icontains=search)
            | Q(donor__email__icontains=search)
            | Q(campaign__title__icontains=search)
        )
    return render(request, "auth/volunteer_applications.html", {
        "applications": applications,
        "status_filter": status_filter,
        "search": search,
        "statuses": VolunteerApplication.Status.choices,
    })


@login_required
@organiser_required
def volunteer_detail(request, pk):
    application = get_object_or_404(
        VolunteerApplication.objects.select_related("donor", "campaign", "donor__profile"), pk=pk
    )
    return render(request, "auth/volunteer_detail.html", {"application": application})


@login_required
@organiser_required
@require_POST
def volunteer_action(request, pk):
    application = get_object_or_404(VolunteerApplication, pk=pk)
    status = request.POST.get("status")
    if status not in (VolunteerApplication.Status.APPROVED, VolunteerApplication.Status.REJECTED):
        messages.error(request, "Choose Approve or Reject to update this application.")
    else:
        with transaction.atomic():
            status_changed = VolunteerApplication.objects.filter(pk=application.pk).exclude(
                status=status
            ).update(status=status)
            if status_changed:
                Notification.objects.create(
                    user=application.donor,
                    campaign=application.campaign,
                    title="Volunteer application update",
                    message=f"Your application for {application.campaign.title} was {dict(VolunteerApplication.Status.choices)[status].lower()}.",
                )
        messages.success(request, f"The application was {status.lower()}.")
    if request.POST.get("source") == "campaign":
        return redirect(f"/organizer/campaigns/{application.campaign_id}/?tab=volunteers")
    return redirect("volunteer_applications")


def _donor_accounts():
    return User.objects.filter(
        Q(profile__role=UserProfile.Role.DONOR)
        | Q(groups__name="Donor")
        | Q(donations__isnull=False)
    ).filter(is_staff=False).distinct()


@login_required
@organiser_required
def donor_list(request):
    donors = _donor_accounts().select_related("profile").order_by("last_name", "first_name", "username")
    status_filter = request.GET.get("status", "all")
    if status_filter == "active":
        donors = donors.filter(is_active=True)
    elif status_filter == "inactive":
        donors = donors.filter(is_active=False)
    else:
        status_filter = "all"
    search = request.GET.get("q", "").strip()
    if search:
        donors = donors.filter(
            Q(username__icontains=search)
            | Q(first_name__icontains=search)
            | Q(last_name__icontains=search)
            | Q(email__icontains=search)
            | Q(profile__phone__icontains=search)
        )
    donor_list = list(donors)
    donor_ids = [donor.pk for donor in donor_list]
    donation_stats = {
        row["donor_id"]: row
        for row in collected_donations(Donation.objects.filter(donor_id__in=donor_ids))
        .values("donor_id").annotate(total=Sum("amount"), count=Count("id"))
    }
    for donor in donor_list:
        stats = donation_stats.get(donor.pk, {})
        donor.total_donated = stats.get("total") or Decimal("0.00")
        donor.donation_count = stats.get("count", 0)
    return render(request, "auth/donor_list.html", {
        "donors": donor_list,
        "status_filter": status_filter,
        "search": search,
    })


@login_required
@organiser_required
def donor_detail(request, pk):
    donor = get_object_or_404(_donor_accounts().select_related("profile"), pk=pk)
    donations = donor.donations.select_related("campaign", "payment").order_by("-created_at")
    total_donated = collected_donations(donations).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    return render(request, "auth/donor_detail.html", {
        "donor": donor,
        "donations": donations,
        "total_donated": total_donated,
        "donation_count": donations.count(),
    })


@login_required
@organiser_required
def donor_edit(request, pk):
    donor = get_object_or_404(_donor_accounts().select_related("profile"), pk=pk)
    form = DonorDetailsForm(request.POST or None, user=donor)
    if request.method == "POST":
        if form.is_valid():
            form.save()
            messages.success(request, "Donor details were updated.")
            return redirect("donor_detail", pk=donor.pk)
        messages.error(request, "Please correct the donor details below.")
    return render(request, "auth/donor_form.html", {"donor": donor, "form": form})


@login_required
@organiser_required
@require_http_methods(["GET", "POST"])
def donor_deactivate(request, pk):
    donor = get_object_or_404(_donor_accounts(), pk=pk)
    if request.method == "POST":
        donor.is_active = False
        donor.save(update_fields=("is_active",))
        messages.success(request, "The donor account was deactivated. Donation and payment records were preserved.")
        return redirect("donor_detail", pk=donor.pk)
    return render(request, "auth/donor_confirm_deactivate.html", {"donor": donor})


@login_required
@organiser_required
@require_POST
def donor_activate(request, pk):
    donor = get_object_or_404(_donor_accounts(), pk=pk)
    donor.is_active = True
    donor.save(update_fields=("is_active",))
    messages.success(request, "The donor account was reactivated.")
    return redirect("donor_detail", pk=donor.pk)
