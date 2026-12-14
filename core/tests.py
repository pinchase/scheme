from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from .models import User, Wallet, Deposit, LedgerEntry, Withdrawal, Activity, ActivitySubmission, PlatformSetting
from .services import confirm_deposit, wallet_summary, request_withdrawal, decide_withdrawal

@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class FinanceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="user@example.com", email="user@example.com", full_name="A User", password="StrongPass!234")
        self.referrer = User.objects.create_user(username="ref@example.com", email="ref@example.com", full_name="Ref User", password="StrongPass!234")
        Wallet.objects.create(user=self.user); Wallet.objects.create(user=self.referrer)
        self.user.referred_by = self.referrer; self.user.save()
        self.deposit = Deposit.objects.create(user=self.user, reference="D-ONE", phone_number="254712345678", gross_amount=100000)

    def test_deposit_fee_referral_and_independent_maturity(self):
        confirmed, created = confirm_deposit(self.deposit.pk, "RCP001", 100000)
        self.assertTrue(created); self.assertEqual(confirmed.fee_amount, 12000); self.assertEqual(confirmed.net_amount, 88000)
        self.assertEqual(confirmed.commission.amount, 2000)
        self.assertEqual(LedgerEntry.objects.filter(reference="deposit:D-ONE").aggregate(v=__import__("django.db.models", fromlist=["Sum"]).Sum("debit"))["v"], 100000)
        self.assertEqual(confirmed.matures_at - confirmed.confirmed_at, timedelta(hours=72))
        self.assertFalse(confirm_deposit(self.deposit.pk, "RCP001", 100000)[1])

    def test_balanced_journal_and_duplicate_receipt(self):
        confirm_deposit(self.deposit.pk, "RCP001", 100000)
        rows = LedgerEntry.objects.filter(reference="deposit:D-ONE")
        self.assertEqual(sum(x.debit for x in rows), sum(x.credit for x in rows))
        second = Deposit.objects.create(user=self.user, reference="D-TWO", phone_number="254712345678", gross_amount=100000)
        with self.assertRaises(Exception): confirm_deposit(second.pk, "RCP001", 100000)

    @patch("core.views.verify_stk_callback")
    def test_duplicate_mpesa_callback_is_idempotent(self, verify):
        from .models import PaymentCallback
        from .services import confirm_deposit
        self.deposit.checkout_id = "ws_CO_test123"; self.deposit.save(update_fields=["checkout_id"])
        def settle(deposit, callback, receipt):
            confirm_deposit(deposit.pk, receipt, deposit.gross_amount)
            return True
        verify.side_effect = settle
        payload = {"Body": {"stkCallback": {"CheckoutRequestID": "ws_CO_test123", "ResultCode": 0, "CallbackMetadata": {"Item": [
            {"Name": "Amount", "Value": 1000}, {"Name": "PhoneNumber", "Value": 254712345678}, {"Name": "MpesaReceiptNumber", "Value": "RCPTSTK1"}
        ]}}}}
        client = APIClient()
        self.assertEqual(client.post("/api/daraja/callback/", payload, format="json").status_code, 200)
        self.assertEqual(client.post("/api/daraja/callback/", payload, format="json").status_code, 200)
        self.deposit.refresh_from_db()
        self.assertEqual(self.deposit.status, "confirmed")
        self.assertEqual(PaymentCallback.objects.count(), 1)
        self.assertEqual(LedgerEntry.objects.filter(reference="deposit:D-ONE").count(), 3)

    def test_maturity_and_withdrawal_reservation(self):
        confirm_deposit(self.deposit.pk, "RCP001", 100000)
        self.assertEqual(wallet_summary(self.user)["restricted"], 88000)
        Deposit.objects.filter(pk=self.deposit.pk).update(matures_at=timezone.now() - timedelta(seconds=1))
        self.user.email_verified = True; self.user.phone_number = "254712345678"; self.user.phone_verified = True; self.user.save()
        summary = wallet_summary(self.user); self.assertEqual(summary["available"], 88000)
        w = request_withdrawal(self.user, 50000, "254712345678")
        self.assertEqual(w.status, "pending")
        self.assertEqual(wallet_summary(self.user)["available"], 38000)
        with self.assertRaises(ValueError): request_withdrawal(self.user, 50000, "254712345678")
        decide_withdrawal(w.pk, self.referrer, False, "Review required")
        self.assertEqual(wallet_summary(self.user)["available"], 88000)

    def test_registration_and_admin_api_isolation(self):
        client = APIClient()
        response = client.post("/api/auth/register/", {"full_name":"New User", "email":"new@example.com", "password":"Stronger!Password092"}, format="json")
        self.assertEqual(response.status_code, 201)
        client.force_authenticate(self.user)
        self.assertEqual(client.get("/api/admin/overview/").status_code, 403)

    def test_activity_reward_requires_budget_and_approval(self):
        confirm_deposit(self.deposit.pk, "RCP001", 100000)
        admin = User.objects.create_superuser(username="admin@example.com", email="admin@example.com", full_name="Admin", password="StrongPass!234")
        activity = Activity.objects.create(title="Survey", category="survey", description="desc", instructions="do it", reward=500, budget_remaining=1000, active=True, created_by=admin)
        sub = ActivitySubmission.objects.create(user=self.user, activity=activity)
        client=APIClient(); client.force_authenticate(admin)
        response=client.post(f"/api/admin/submissions/{sub.pk}/decision/", {"approve":True}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(LedgerEntry.objects.filter(reference=f"activity:{sub.pk}").count(), 2)
