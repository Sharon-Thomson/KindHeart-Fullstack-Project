from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.test import Client, TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test.utils import override_settings
from django.utils import timezone
from tempfile import TemporaryDirectory
from io import BytesIO
import os
from PIL import Image
from django.urls import reverse

from .models import (
    Campaign,
    CampaignCategory,
    CampaignUpdate,
    CampaignUpdateRead,
    Category,
    Donation,
    Notification,
    Payment,
    UserProfile,
    VolunteerApplication,
)


class DonationPageTests(TestCase):
    def test_donation_pages_use_the_static_stylesheet(self):
        for page in ("donate", "donation_list"):
            with self.subTest(page=page):
                response = self.client.get(reverse(page))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'href="/static/css/style.css"')

    def test_submitted_donation_appears_on_donation_list(self):
        response = self.client.post(
            reverse("donate"),
            {
                "name": "A Kind Donor",
                "email": "donor@example.com",
                "cause": "education",
                "amount": "500",
                "message": "For every learner.",
            },
        )

        self.assertRedirects(response, reverse("donation_list"))
        self.assertEqual(Donation.objects.count(), 1)

        list_response = self.client.get(reverse("donation_list"))
        self.assertContains(list_response, "A Kind Donor")
        self.assertContains(list_response, "donor@example.com")
        self.assertContains(list_response, "For every learner.")

    def test_custom_amount_is_added_to_selected_suggested_amount(self):
        response = self.client.post(reverse("donate"), {
            "name": "A Kind Donor",
            "email": "donor@example.com",
            "amount": "500",
            "custom_amount": "250",
        })

        self.assertRedirects(response, reverse("donation_list"))
        donation = Donation.objects.get()
        self.assertEqual(donation.amount, Decimal("750.00"))
class AuthenticationFlowTests(TestCase):
    def test_auth_pages_use_shared_site_navigation_and_footer(self):
        for page in ("login", "signup"):
            with self.subTest(page=page):
                response = self.client.get(reverse(page))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, '<nav class="site-nav"')
                self.assertContains(response, "Compassion, made possible together.")
                self.assertContains(response, 'class="auth-page"')

    def test_invalid_login_and_signup_still_show_validation_errors(self):
        login_response = self.client.post(reverse("login"), {"username": "missing", "password": "wrong"})
        self.assertEqual(login_response.status_code, 200)
        self.assertContains(login_response, "The username or password was not recognized.")

        signup_response = self.client.post(reverse("signup"), {
            "username": "newdonor", "first_name": "New", "last_name": "Donor",
            "email": "donor@example.com", "password1": "A-strong-passphrase-93",
            "password2": "A-different-passphrase-93",
        })
        self.assertEqual(signup_response.status_code, 200)
        self.assertContains(signup_response, "The two password fields didn’t match.")
        self.assertFalse(User.objects.filter(username="newdonor").exists())

    def test_signup_creates_donor_and_logs_them_in(self):
        response = self.client.post(reverse('signup'), {
            'username': 'newdonor', 'first_name': 'New', 'last_name': 'Donor',
            'email': 'donor@example.com', 'password1': 'A-strong-passphrase-93',
            'password2': 'A-strong-passphrase-93',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url.split('?')[0], reverse('home'))
        user = User.objects.get(username='newdonor')
        self.assertEqual(user.first_name, "New")
        self.assertEqual(user.last_name, "Donor")
        self.assertEqual(user.email, "donor@example.com")
        self.assertTrue(user.check_password("A-strong-passphrase-93"))
        self.assertTrue(user.groups.filter(name='Donor').exists())
        self.assertEqual(user.profile.role, UserProfile.Role.DONOR)
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)

    def test_login_redirects_staff_and_donors_by_role(self):
        donor = User.objects.create_user(username='donor', password='safe-pass-123')
        staff = User.objects.create_user(username='staff', password='safe-pass-123', is_staff=True)
        for user, destination in ((donor, 'home'), (staff, 'admin_dashboard')):
            self.client.logout()
            response = self.client.post(reverse('login'), {
                'username': user.username, 'password': 'safe-pass-123',
            })
            self.assertRedirects(response, reverse(destination))

    def test_login_dashboard_messages_roles_and_last_visit_cookie(self):
        donor = User.objects.create_user(username="welcome-donor", password="safe-pass-123")
        UserProfile.objects.create(user=donor, role=UserProfile.Role.DONOR)
        staff = User.objects.create_user(username="welcome-admin", password="safe-pass-123", is_staff=True)
        for user, route, role in ((donor, "profile", "Donor"), (staff, "admin_dashboard", "Administrator")):
            self.client.logout()
            self.client.post(reverse("login"), {"username": user.username, "password": "safe-pass-123"})
            response = self.client.get(reverse(route))
            self.assertContains(response, f"Welcome back, {user.username}!")
            self.assertContains(response, f"Logged in as {role}")
            self.assertContains(response, "This is your first visit!")
            self.assertIn("last_visit", response.cookies)
            self.client.cookies["last_visit"] = response.cookies["last_visit"].value
            response = self.client.get(reverse(route))
            self.assertContains(response, "Your last visit was:")

    def test_expired_session_redirect_shows_message_only_when_session_was_stale(self):
        self.assertNotContains(self.client.get(reverse("login")), "Your session has expired")
        user = User.objects.create_user(username="expired", password="safe-pass-123")
        UserProfile.objects.create(user=user, role=UserProfile.Role.DONOR)
        self.client.force_login(user)
        session_key = self.client.session.session_key
        Session.objects.filter(session_key=session_key).delete()
        response = self.client.get(reverse("profile"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("session_expired=1", response.url)
        response = self.client.get(response.url)
        self.assertContains(response, "Your session has expired. Please log in again.")
        self.assertNotEqual(session_key, self.client.session.session_key)

    def test_admin_dashboard_is_staff_only(self):
        donor = User.objects.create_user(username='donor', password='safe-pass-123')
        self.client.force_login(donor)
        response = self.client.get(reverse('admin_dashboard'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url.split('?')[0], reverse('home'))
        staff = User.objects.create_user(username='staff', password='safe-pass-123', is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse('admin_dashboard')).status_code, 200)

    def test_logout_requires_post_and_clears_session(self):
        user = User.objects.create_user(username='donor', password='safe-pass-123')
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)
        response = self.client.post(reverse('logout'))
        self.assertRedirects(response, reverse('home'))
        self.assertNotIn('_auth_user_id', self.client.session)


class DonorProfilePageTests(TestCase):
    def setUp(self):
        self.donor = User.objects.create_user(
            username="maya", password="safe-pass-123", first_name="Maya",
            last_name="Chen", email="maya@example.com",
        )
        self.profile = UserProfile.objects.create(
            user=self.donor, role=UserProfile.Role.DONOR,
            phone="+91 98765 43210", address="12 Kindness Lane",
        )
        self.other_donor = User.objects.create_user(
            username="other", password="safe-pass-123", first_name="Other",
            last_name="Donor", email="other@example.com",
        )
        UserProfile.objects.create(user=self.other_donor, role=UserProfile.Role.DONOR)
        self.organizer = User.objects.create_user(
            username="organizer", password="safe-pass-123", is_staff=True,
        )
        self.campaign = self.make_campaign("Supported cause")
        self.client.force_login(self.donor)

    def make_campaign(self, title):
        return Campaign.objects.create(
            title=title,
            description=f"Information about {title} and how to help.",
            donation_goal=Decimal("5000.00"),
            volunteer_goal=5,
            location="KindHeart community",
            start_date=date(2026, 1, 10),
            end_date=date(2026, 2, 10),
            status=Campaign.Status.ACTIVE,
            created_by=self.organizer,
        )

    @staticmethod
    def image_upload(name="avatar.png", fmt="PNG", size=(16, 16)):
        buffer = BytesIO()
        image = Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3)) if size[0] > 1000 else Image.new("RGB", size, "#b85f45")
        image.save(buffer, format=fmt)
        return SimpleUploadedFile(name, buffer.getvalue(), content_type=f"image/{fmt.lower()}")

    def test_profile_image_upload_display_replacement_and_removal(self):
        with TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):
            upload = self.image_upload()
            response = self.client.post(reverse("profile"), {
                "first_name": "Maya", "last_name": "Chen", "email": "maya@example.com",
                "phone": "+91 98765 43210", "address": "12 Kindness Lane", "profile_image": upload,
            })
            self.assertRedirects(response, reverse("profile"), fetch_redirect_response=False)
            self.profile.refresh_from_db()
            old_name = self.profile.profile_image.name
            self.assertTrue(self.profile.profile_image.storage.exists(old_name))
            page = self.client.get(reverse("profile"))
            self.assertContains(page, self.profile.profile_image.url)
            self.assertContains(page, 'enctype="multipart/form-data"')

            response = self.client.post(reverse("profile"), {
                "first_name": "Maya", "last_name": "Chen", "email": "maya@example.com",
                "phone": "+91 98765 43210", "address": "12 Kindness Lane",
                "profile_image": self.image_upload("new.webp", "WEBP"),
            })
            self.assertRedirects(response, reverse("profile"), fetch_redirect_response=False)
            self.profile.refresh_from_db()
            self.assertNotEqual(self.profile.profile_image.name, old_name)
            self.assertFalse(self.profile.profile_image.storage.exists(old_name))

            response = self.client.post(reverse("profile"), {"remove_profile_image": "1"})
            self.assertRedirects(response, reverse("profile"), fetch_redirect_response=False)
            self.profile.refresh_from_db()
            self.assertFalse(self.profile.profile_image)
            self.assertContains(self.client.get(reverse("profile")), 'aria-label="Maya Chen initials"')

    def test_profile_image_rejects_invalid_type_and_over_5mb(self):
        with TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):
            base = {"first_name": "Maya", "last_name": "Chen", "email": "maya@example.com",
                    "phone": "+91 98765 43210", "address": "12 Kindness Lane"}
            invalid_type = self.client.post(reverse("profile"), {**base, "profile_image": SimpleUploadedFile("bad.txt", b"not image", content_type="text/plain")})
            self.assertEqual(invalid_type.status_code, 200)
            self.assertTrue(invalid_type.context["form"].errors["profile_image"])
            oversized = self.client.post(reverse("profile"), {**base, "profile_image": self.image_upload(size=(1400, 1400))})
            self.assertEqual(oversized.status_code, 200)
            self.assertContains(oversized, "5 MB or smaller")

    def test_admin_can_manage_own_image_and_other_user_image_is_untouched(self):
        with TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):
            other_profile = self.other_donor.profile
            other_profile.profile_image = self.image_upload("other.png")
            other_profile.save()
            other_name = other_profile.profile_image.name
            self.client.force_login(self.organizer)
            response = self.client.post(reverse("profile"), {
                "first_name": "Admin", "last_name": "User", "email": "organizer@example.com",
                "phone": "", "address": "", "profile_image": self.image_upload("admin.png"),
            })
            self.assertRedirects(response, reverse("profile"), fetch_redirect_response=False)
            self.assertTrue(self.organizer.profile.profile_image)
            other_profile.refresh_from_db()
            self.assertEqual(other_profile.profile_image.name, other_name)

    def make_donation(self, *, donor=None, campaign=None, amount="100.00", payment_status=None, suffix="x"):
        donor = donor or self.donor
        donation = Donation.objects.create(
            name=donor.get_full_name() or donor.username,
            email=donor.email or "donor@example.com",
            cause=campaign.title if campaign else "Where needed most",
            amount=Decimal(amount),
            message="Thank you for this work.",
            donor=donor,
            campaign=campaign,
        )
        if payment_status:
            Payment.objects.create(
                donation=donation,
                transaction_reference=f"PROFILE-{suffix}-{donation.pk}",
                status=payment_status,
            )
        return donation

    def test_profile_defaults_to_read_view_and_edit_form_is_closed(self):
        response = self.client.get(reverse("profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Welcome, Maya Chen")
        self.assertContains(response, "MC")
        self.assertContains(response, "12 Kindness Lane")
        self.assertContains(response, "Edit Profile")
        self.assertContains(response, '<details class="profile-edit-disclosure">', html=False)
        self.assertNotContains(response, '<details class="profile-edit-disclosure" open>', html=False)
        self.assertContains(response, "Cancel")

    def test_profile_edit_validates_saves_and_cancel_is_a_read_only_return(self):
        invalid_response = self.client.post(reverse("profile"), {
            "first_name": "Maya", "last_name": "Chen", "email": "not-an-email",
            "phone": "phone-number", "address": "12 Kindness Lane",
        })
        self.assertEqual(invalid_response.status_code, 200)
        self.assertContains(invalid_response, "Enter a valid phone number")
        self.assertContains(invalid_response, "Enter a valid email address")
        self.assertTrue(invalid_response.context["profile_editing"])

        response = self.client.post(reverse("profile"), {
            "first_name": "Maya", "last_name": "Rivera", "email": "maya.rivera@example.com",
            "phone": "+91 98765 43210", "address": "New address, Bengaluru",
        })
        self.assertRedirects(response, reverse("profile"), fetch_redirect_response=False)
        self.donor.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(self.donor.last_name, "Rivera")
        self.assertEqual(self.donor.email, "maya.rivera@example.com")
        self.assertEqual(self.profile.address, "New address, Bengaluru")
        updated_response = self.client.get(reverse("profile"))
        self.assertContains(updated_response, "New address, Bengaluru")
        self.assertContains(updated_response, "Your profile details were saved.")
        self.assertContains(updated_response, f'href="{reverse("profile")}#personal-information"')

    def test_donation_summary_counts_only_successful_or_legacy_records(self):
        self.make_donation(amount="100.00", payment_status=Payment.Status.COMPLETED, suffix="completed")
        self.make_donation(amount="50.00", suffix="legacy")
        self.make_donation(amount="80.00", payment_status=Payment.Status.PENDING, suffix="pending")
        self.make_donation(amount="25.00", payment_status=Payment.Status.FAILED, suffix="failed")

        response = self.client.get(reverse("profile"))
        self.assertEqual(response.context["total_donated"], Decimal("150.00"))
        self.assertEqual(response.context["successful_donation_count"], 2)
        self.assertEqual(response.context["donations"], sorted(response.context["donations"], key=lambda item: item.created_at, reverse=True))
        self.assertContains(response, "Completed")
        self.assertContains(response, "Pending")
        self.assertContains(response, "Failed")
        self.assertContains(response, "View Donation Details")

    def test_volunteer_applications_show_status_and_approved_campaign_guidance(self):
        campaigns = [self.campaign, self.make_campaign("Second cause"), self.make_campaign("Third cause")]
        for campaign, status in zip(campaigns, (
            VolunteerApplication.Status.APPROVED,
            VolunteerApplication.Status.PENDING,
            VolunteerApplication.Status.REJECTED,
        )):
            VolunteerApplication.objects.create(
                donor=self.donor, campaign=campaign, status=status,
                message="I would like to help.",
            )

        response = self.client.get(reverse("profile"))
        self.assertEqual(len(response.context["applications"]), 3)
        self.assertContains(response, "Approved")
        self.assertContains(response, "Pending")
        self.assertContains(response, "Rejected")
        self.assertContains(response, "Volunteering dates")
        self.assertContains(response, "Campaign instructions")
        self.assertContains(response, "View Application Details")

    def test_updates_and_notifications_are_scoped_to_donors_campaigns_and_account(self):
        self.make_donation(campaign=self.campaign)
        related_update = CampaignUpdate.objects.create(
            campaign=self.campaign, admin=self.organizer,
            title="Local progress", content="The community center is ready.",
        )
        volunteer_campaign = self.make_campaign("Volunteered cause")
        VolunteerApplication.objects.create(donor=self.donor, campaign=volunteer_campaign)
        volunteer_update = CampaignUpdate.objects.create(
            campaign=volunteer_campaign, admin=self.organizer,
            title="Volunteer day scheduled", content="Meet at the community hall.",
        )
        unrelated_campaign = self.make_campaign("Unrelated cause")
        CampaignUpdate.objects.create(
            campaign=unrelated_campaign, admin=self.organizer,
            title="Private update", content="This must not be visible.",
        )
        own_notification = Notification.objects.create(
            user=self.donor, campaign=self.campaign,
            title="Your campaign update", message="New progress is available.",
        )
        other_notification = Notification.objects.create(
            user=self.other_donor, campaign=self.campaign,
            title="Other donor notice", message="Private donor message.",
        )

        response = self.client.get(reverse("profile"))
        self.assertContains(response, related_update.title)
        self.assertContains(response, related_update.content)
        self.assertContains(response, volunteer_update.title)
        self.assertContains(response, volunteer_update.content)
        self.assertContains(response, own_notification.title)
        self.assertNotContains(response, "Private update")
        self.assertNotContains(response, other_notification.title)
        self.assertNotContains(response, "Private donor message.")

        self.assertEqual(
            self.client.post(reverse("mark_notification_read", args=[other_notification.pk])).status_code,
            404,
        )
        self.assertFalse(own_notification.is_read)
        self.assertRedirects(
            self.client.post(reverse("mark_notification_read", args=[own_notification.pk])),
            reverse("profile"),
        )
        own_notification.refresh_from_db()
        self.assertTrue(own_notification.is_read)

    def test_profile_is_private_to_the_logged_in_donor(self):
        self.make_donation(amount="999.00", campaign=self.campaign)
        self.client.force_login(self.other_donor)
        response = self.client.get(reverse("profile"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Maya Chen")
        self.assertEqual(self.client.get(reverse("profile")).context["donations"], [])

        self.client.force_login(self.organizer)
        self.assertEqual(self.client.get(reverse("profile")).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("profile")).status_code, 302)

    def test_profile_activity_lists_render_pagination_and_newest_first(self):
        for index in range(4):
            self.make_donation(suffix=f"page-{index}")
        VolunteerApplication.objects.bulk_create([
            VolunteerApplication(donor=self.donor, campaign=self.make_campaign(f"Volunteer page {index}"))
            for index in range(4)
        ])
        notifications = [
            Notification.objects.create(user=self.donor, title=f"Notice {index}", message="Activity")
            for index in range(4)
        ]
        updates = []
        for index in range(4):
            campaign = self.make_campaign(f"Update campaign {index}")
            self.make_donation(campaign=campaign, suffix=f"update-page-{index}")
            updates.append(CampaignUpdate.objects.create(campaign=campaign, admin=self.organizer, title=f"Update {index}", content="Progress"))

        response = self.client.get(reverse("profile"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["donations"], sorted(response.context["donations"], key=lambda item: item.created_at, reverse=True))
        self.assertEqual(response.context["applications"], sorted(response.context["applications"], key=lambda item: (item.application_date, item.pk), reverse=True))
        self.assertEqual(len(response.context["notifications"]), 4)
        self.assertEqual(response.context["campaign_updates"], sorted(updates, key=lambda item: (item.created_at, item.pk), reverse=True))
        self.assertContains(response, 'data-page-size="3"')
        self.assertContains(response, "Previous donations")
        self.assertContains(response, "Next donations")
        self.assertContains(response, "All")
        self.assertContains(response, "Unread")
        self.assertContains(response, "Read")
        self.assertEqual(response.context["donations"][0].created_at, max(item.created_at for item in response.context["donations"]))
        self.assertEqual(response.context["notifications"][0].pk, notifications[-1].pk)

    def test_campaign_update_read_status_is_per_donor_and_csrf_protected(self):
        self.make_donation(campaign=self.campaign)
        self.make_donation(donor=self.other_donor, campaign=self.campaign, suffix="other-donor")
        update = CampaignUpdate.objects.create(
            campaign=self.campaign, admin=self.organizer,
            title="Shared campaign update", content="Progress for everyone.",
        )
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.donor)
        profile_response = csrf_client.get(reverse("profile"))
        self.assertEqual(profile_response.status_code, 200)
        csrf_token = csrf_client.cookies["csrftoken"].value
        url = reverse("mark_campaign_update_read", args=[update.pk])
        self.assertEqual(csrf_client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest").status_code, 403)
        response = csrf_client.post(
            url, HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_read"])
        self.assertTrue(CampaignUpdateRead.objects.filter(campaign_update=update, donor=self.donor).exists())
        self.assertFalse(CampaignUpdateRead.objects.filter(campaign_update=update, donor=self.other_donor).exists())
        donor_refresh = csrf_client.get(reverse("profile"))
        self.assertTrue(donor_refresh.context["campaign_updates"][0].is_read)

        self.client.force_login(self.other_donor)
        other_response = self.client.get(reverse("profile"))
        self.assertContains(other_response, 'data-read="false"')
        self.assertContains(other_response, update.title)
        self.assertFalse(other_response.context["campaign_updates"][0].is_read)

    def test_notification_read_filter_data_and_ajax_read_persistence(self):
        unread = Notification.objects.create(user=self.donor, title="Unread notice", message="Please read.")
        read = Notification.objects.create(user=self.donor, title="Read notice", message="Already read.", is_read=True)
        response = self.client.get(reverse("profile"))
        self.assertContains(response, 'data-read-filter="all"')
        self.assertContains(response, 'data-read-filter="unread"')
        self.assertContains(response, 'data-read-filter="read"')
        self.assertContains(response, 'data-read="false"')
        self.assertContains(response, 'data-read="true"')

        response = self.client.post(
            reverse("mark_notification_read", args=[unread.pk]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        unread.refresh_from_db()
        self.assertTrue(unread.is_read)
        refreshed = self.client.get(reverse("profile"))
        self.assertContains(refreshed, 'data-read="true"')
        self.assertTrue(read.is_read)


class VolunteerApplicationFlowTests(TestCase):
    def setUp(self):
        self.donor = User.objects.create_user(username="volunteer", password="safe-pass-123", first_name="Vera", email="vera@example.com")
        UserProfile.objects.create(user=self.donor, role=UserProfile.Role.DONOR, phone="+91 98765 43210")
        self.other = User.objects.create_user(username="other-volunteer", password="safe-pass-123")
        UserProfile.objects.create(user=self.other, role=UserProfile.Role.DONOR)
        self.organizer = User.objects.create_user(username="volunteer-admin", password="safe-pass-123", is_staff=True)
        self.campaign = Campaign.objects.create(
            title="Community garden", description="Help local families", donation_goal=Decimal("1000"),
            volunteer_goal=4, location="Bengaluru", start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31), status=Campaign.Status.ACTIVE, created_by=self.organizer,
        )

    def payload(self, campaign=None, **extra):
        data = {"campaign": campaign or self.campaign.pk, "phone": "+91 98765 43210", "skills": "Gardening", "availability_start_date": "2026-05-01", "availability_end_date": "2026-05-31", "message": "Happy to help."}
        data.update(extra)
        return data

    def test_application_submission_and_profile_reflect_saved_record(self):
        self.client.force_login(self.donor)
        response = self.client.post(reverse("volunteer"), self.payload())
        self.assertRedirects(response, reverse("volunteer"))
        application = VolunteerApplication.objects.get()
        self.assertEqual(application.donor, self.donor)
        self.assertEqual(application.campaign, self.campaign)
        self.assertEqual(application.status, VolunteerApplication.Status.PENDING)
        self.assertEqual(application.skills, "Gardening")
        self.assertEqual(application.availability_start_date, date(2026, 5, 1))
        self.assertEqual(application.availability_end_date, date(2026, 5, 31))
        self.assertContains(self.client.get(reverse("profile")), "Community garden")
        self.assertContains(self.client.get(reverse("profile")), "Pending")

    def test_optional_and_allowed_uploads_and_invalid_uploads(self):
        with TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):
            self.client.force_login(self.donor)
            response = self.client.post(reverse("volunteer"), self.payload())
            self.assertRedirects(response, reverse("volunteer"))
            self.assertFalse(VolunteerApplication.objects.get().document)
            for extension in ("pdf", "doc", "docx"):
                app = Campaign.objects.create(
                    title=f"Garden {extension}", description="Test", donation_goal=Decimal("100"), volunteer_goal=2,
                    location="Bengaluru", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
                    status=Campaign.Status.ACTIVE, created_by=self.organizer,
                )
                upload = SimpleUploadedFile(f"resume.{extension}", b"sample document", content_type="application/octet-stream")
                response = self.client.post(reverse("volunteer"), self.payload(app.pk, document=upload))
                self.assertRedirects(response, reverse("volunteer"))
                self.assertTrue(VolunteerApplication.objects.get(campaign=app).document.name.startswith("volunteer_documents/"))
            for name, content in (("notes.txt", b"text"), ("large.pdf", b"x" * (5 * 1024 * 1024 + 1))):
                invalid_campaign = Campaign.objects.create(
                    title=name, description="Test", donation_goal=Decimal("100"), volunteer_goal=2,
                    location="Bengaluru", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
                    status=Campaign.Status.ACTIVE, created_by=self.organizer,
                )
                upload = SimpleUploadedFile(name, content)
                response = self.client.post(reverse("volunteer"), self.payload(invalid_campaign.pk, document=upload))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Upload a PDF, DOC, or DOCX file." if name.endswith("txt") else "File must be 5 MB or smaller.")
                self.assertFalse(VolunteerApplication.objects.filter(campaign=invalid_campaign).exists())

    def test_donor_cannot_download_another_donors_document(self):
        application = VolunteerApplication.objects.create(donor=self.donor, campaign=self.campaign)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("volunteer_document", args=[application.pk])).status_code, 404)

    def test_availability_requires_a_valid_start_and_end_date_range(self):
        self.client.force_login(self.donor)
        incomplete = self.payload(availability_end_date="")
        response = self.client.post(reverse("volunteer"), incomplete)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter both availability dates, or leave both blank.")
        reversed_range = self.payload(availability_start_date="2026-06-01", availability_end_date="2026-05-31")
        response = self.client.post(reverse("volunteer"), reversed_range)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The end date must be on or after the start date.")
        self.assertEqual(VolunteerApplication.objects.count(), 0)

    def test_admin_status_change_notifies_donor_and_profile_shows_new_status(self):
        application = VolunteerApplication.objects.create(donor=self.donor, campaign=self.campaign)
        self.client.force_login(self.organizer)
        response = self.client.post(reverse("volunteer_action", args=[application.pk]), {"status": "APPROVED"})
        self.assertRedirects(response, reverse("volunteer_applications"))
        application.refresh_from_db()
        self.assertEqual(application.status, VolunteerApplication.Status.APPROVED)
        notification = Notification.objects.get(user=self.donor, campaign=self.campaign)
        self.assertIn("approved", notification.message)
        self.client.force_login(self.donor)
        profile_response = self.client.get(reverse("profile"))
        self.assertContains(profile_response, "Approved")
        self.assertContains(profile_response, "Volunteer application update")

    def test_campaign_selection_is_limited_to_active_campaigns_and_duplicate_is_blocked(self):
        closed = Campaign.objects.create(
            title="Closed campaign", description="Closed", donation_goal=Decimal("100"), volunteer_goal=2,
            location="Bengaluru", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
            status=Campaign.Status.COMPLETED, created_by=self.organizer,
        )
        self.client.force_login(self.donor)
        self.client.post(reverse("volunteer"), self.payload())
        response = self.client.post(reverse("volunteer"), self.payload())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You have already applied to this campaign.")
        self.assertEqual(VolunteerApplication.objects.count(), 1)
        self.assertContains(self.client.get(reverse("volunteer")), "Community garden")
        self.assertNotContains(self.client.get(reverse("volunteer")), "Closed campaign")


class CampaignCategoryManagementTests(TestCase):
    def setUp(self):
        self.organizer = User.objects.create_user(username="category-admin", password="safe-pass-123", is_staff=True)
        self.client.force_login(self.organizer)
        self.first = Category.objects.create(name="Education", description="Learning support")
        self.second = Category.objects.create(name="Food Aid", description="Meals and essentials")

    def campaign_payload(self, **extra):
        payload = {
            "title": "Community support", "description": "A local campaign", "donation_goal": "2500",
            "volunteer_goal": "8", "location": "Bengaluru", "image_url": "",
            "start_date": "2026-01-01", "end_date": "2026-12-31", "status": Campaign.Status.ACTIVE,
        }
        payload.update(extra)
        return payload

    def test_custom_category_is_normalized_and_existing_match_is_reused(self):
        existing = Category.objects.create(name="Youth Care", description="Existing category")
        response = self.client.post(reverse("campaign_list"), self.campaign_payload(categories=[self.first.pk], custom_category="  YOUTH   care  "))
        self.assertRedirects(response, reverse("campaign_list"))
        campaign = Campaign.objects.get(title="Community support")
        self.assertEqual(Category.objects.filter(name__iexact="Youth Care").count(), 1)
        self.assertSetEqual(set(campaign.campaign_categories.values_list("category_id", flat=True)), {self.first.pk, existing.pk})

    def test_custom_category_is_created_and_associated_on_campaign_submit(self):
        response = self.client.post(reverse("campaign_list"), self.campaign_payload(categories=[self.first.pk], custom_category="  Youth   Arts  "))
        self.assertRedirects(response, reverse("campaign_list"))
        campaign = Campaign.objects.get(title="Community support")
        custom_category = Category.objects.get(name="Youth Arts")
        self.assertSetEqual(set(campaign.campaign_categories.values_list("category_id", flat=True)), {self.first.pk, custom_category.pk})

    def test_campaign_creation_assigns_multiple_categories(self):
        response = self.client.post(reverse("campaign_list"), self.campaign_payload(categories=[self.first.pk, self.second.pk]))
        self.assertRedirects(response, reverse("campaign_list"))
        campaign = Campaign.objects.get(title="Community support")
        self.assertSetEqual(set(campaign.campaign_categories.values_list("category_id", flat=True)), {self.first.pk, self.second.pk})
        self.assertEqual(CampaignCategory.objects.filter(campaign=campaign).count(), 2)

    def test_edit_shows_existing_checks_and_updates_relations_without_duplicates(self):
        campaign = Campaign.objects.create(
            title="Existing campaign", description="Existing", donation_goal=Decimal("1000"), volunteer_goal=2,
            location="Bengaluru", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
            status=Campaign.Status.ACTIVE, created_by=self.organizer,
        )
        CampaignCategory.objects.create(campaign=campaign, category=self.first)
        get_response = self.client.get(reverse("campaign_edit", args=[campaign.pk]))
        self.assertContains(get_response, f'name="categories" value="{self.first.pk}" checked')
        self.assertContains(get_response, "Existing Categories")
        self.assertContains(get_response, "Custom Category")
        response = self.client.post(reverse("campaign_edit", args=[campaign.pk]), self.campaign_payload(title="Existing campaign", categories=[self.second.pk]))
        self.assertRedirects(response, reverse("campaign_detail", args=[campaign.pk]))
        self.assertSetEqual(set(campaign.campaign_categories.values_list("category_id", flat=True)), {self.second.pk})
        self.assertEqual(CampaignCategory.objects.filter(campaign=campaign).count(), 1)
        response = self.client.post(reverse("campaign_edit", args=[campaign.pk]), self.campaign_payload(title="Existing campaign", categories=[self.second.pk], custom_category="New Cause"))
        self.assertRedirects(response, reverse("campaign_detail", args=[campaign.pk]))
        new_category = Category.objects.get(name="New Cause")
        self.assertSetEqual(set(campaign.campaign_categories.values_list("category_id", flat=True)), {self.second.pk, new_category.pk})
        self.assertEqual(CampaignCategory.objects.filter(campaign=campaign).count(), 2)
