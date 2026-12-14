import base64, os, uuid
from decimal import Decimal
from django.core import signing
from django.core.mail import send_mail
from django.db import transaction
from django.db import connection
from django.db.models import Sum
from django.utils import timezone
from rest_framework import generics, permissions
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import User, Wallet, Deposit, Withdrawal, LedgerEntry, Activity, ActivitySubmission, PaymentCallback, FraudFlag, AdminAuditLog, Notification, PlatformSetting
from .serializers import RegisterSerializer, ProfileSerializer, DepositSerializer, WithdrawalSerializer, ActivitySerializer, SubmissionSerializer, TransactionSerializer, NotificationSerializer
from .services import wallet_summary, request_withdrawal, decide_withdrawal, stk_push, confirm_deposit

class RegisterView(generics.CreateAPIView):
    permission_classes = [permissions.AllowAny]; serializer_class = RegisterSerializer

@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def health(request):
    try:
        connection.ensure_connection()
        return Response({"status": "ok", "database": "ok"})
    except Exception:
        return Response({"status": "unavailable"}, status=503)

class VerifyEmailView(APIView):
    permission_classes = [permissions.AllowAny]
    def post(self, request):
        try:
            data = signing.loads(request.data.get("token", ""), salt="email-verify", max_age=86400)
            user = User.objects.get(pk=data["uid"]); user.email_verified = True; user.save(update_fields=["email_verified"])
            Notification.objects.create(user=user, title="Email verified", body="Your email address has been verified.")
            return Response({"verified": True})
        except Exception: return Response({"detail": "Invalid or expired verification token"}, status=400)

class PasswordResetRequest(APIView):
    permission_classes = [permissions.AllowAny]
    def post(self, request):
        # Always return the same response to prevent account discovery.
        email = str(request.data.get("email", "")).lower().strip()
        user = User.objects.filter(email=email, is_active=True).first()
        if user:
            from django.contrib.auth.tokens import PasswordResetTokenGenerator
            from django.utils.http import urlsafe_base64_encode
            from django.utils.encoding import force_bytes
            token = PasswordResetTokenGenerator().make_token(user)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            import os
            origin = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
            send_mail("Reset your Tawi password", f"Open this link to reset your password: {origin}/?reset_uid={uid}&reset_token={token}", None, [email], fail_silently=True)
        return Response({"detail": "If an account exists, password reset instructions have been sent."})

class PasswordResetConfirm(APIView):
    permission_classes = [permissions.AllowAny]
    def post(self, request):
        try:
            from django.contrib.auth.tokens import PasswordResetTokenGenerator
            from django.utils.http import urlsafe_base64_decode
            from django.contrib.auth.password_validation import validate_password
            uid = urlsafe_base64_decode(request.data.get("uid", "")).decode()
            user = User.objects.get(pk=uid)
            if not PasswordResetTokenGenerator().check_token(user, request.data.get("token", "")): raise ValueError()
            password = request.data.get("new_password", "")
            validate_password(password, user)
            user.set_password(password); user.save(update_fields=["password"])
            return Response({"changed": True})
        except Exception: return Response({"detail": "Invalid reset token or password"}, status=400)

class ProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = ProfileSerializer
    def get_object(self): return self.request.user

class PasswordChangeView(APIView):
    def post(self, request):
        from django.contrib.auth.password_validation import validate_password
        if not request.user.check_password(request.data.get("current_password", "")): return Response({"detail": "Current password is incorrect"}, status=400)
        try: validate_password(request.data.get("new_password", ""), request.user)
        except Exception as exc: return Response({"detail": list(exc.messages)}, status=400)
        request.user.set_password(request.data["new_password"]); request.user.save(); return Response({"changed": True})

class WalletView(APIView):
    def get(self, request):
        Wallet.objects.get_or_create(user=request.user)
        return Response(wallet_summary(request.user))

class DepositView(APIView):
    def post(self, request):
        if request.user.locked: return Response({"detail": "Account is locked"}, status=403)
        s = DepositSerializer(data=request.data); s.is_valid(raise_exception=True)
        amount = int(Decimal(s.validated_data["amount"]) * 100)
        if Decimal(s.validated_data["amount"]) % 1:
            return Response({"detail": "M-Pesa deposits must be entered in whole shillings"}, status=400)
        minimum = int(PlatformSetting.objects.filter(key="minimum_deposit_minor").values_list("value", flat=True).first() or 10000)
        if amount < minimum: return Response({"detail": f"Minimum deposit is KSh {minimum / 100:.2f}"}, status=400)
        phone = s.validated_data["phone_number"].replace("+", "").replace(" ", "")
        if phone.startswith("0"): phone = "254" + phone[1:]
        if not phone.startswith("254") or len(phone) != 12: return Response({"detail": "Enter a valid Kenyan M-Pesa number"}, status=400)
        Wallet.objects.get_or_create(user=request.user)
        dep = Deposit.objects.create(user=request.user, reference=uuid.uuid4().hex[:20].upper(), phone_number=phone, gross_amount=amount)
        try: result = stk_push(dep)
        except Exception as exc:
            # A timed-out request may have been accepted upstream. Keep the attempt for callback reconciliation.
            return Response({"detail": "Payment status is not yet known. Check your deposit history before retrying.", "reference": dep.reference, "status": dep.status}, status=503)
        return Response({**result, "status": dep.status}, status=201)

class WithdrawalView(APIView):
    def get(self, request): return Response(list(request.user.withdrawals.order_by("-created_at").values("id", "reference", "amount", "status", "created_at")))
    def post(self, request):
        s = WithdrawalSerializer(data=request.data); s.is_valid(raise_exception=True)
        amount = int(Decimal(s.validated_data["amount"]) * 100)
        phone = s.validated_data["phone_number"].replace("+", "").replace(" ", "")
        try: w = request_withdrawal(request.user, amount, phone)
        except ValueError as exc: return Response({"detail": str(exc)}, status=400)
        return Response({"reference": w.reference, "status": w.status}, status=201)

class TransactionView(generics.ListAPIView):
    serializer_class = TransactionSerializer
    def get_queryset(self): return LedgerEntry.objects.filter(user=self.request.user).order_by("-created_at")[:200]

class ActivityList(generics.ListAPIView):
    serializer_class = ActivitySerializer
    def get_queryset(self): return Activity.objects.filter(active=True, budget_remaining__gte=1).order_by("-created_at")

class SubmitActivity(APIView):
    def post(self, request, activity_id):
        if request.user.locked: return Response({"detail": "Account is locked"}, status=403)
        activity = Activity.objects.filter(pk=activity_id, active=True).first()
        if not activity: return Response({"detail": "Activity unavailable"}, status=404)
        if ActivitySubmission.objects.filter(activity=activity, user=request.user).exclude(status="rejected").exists(): return Response({"detail": "You already have an active submission"}, status=409)
        s = SubmissionSerializer(data=request.data); s.is_valid(raise_exception=True)
        sub = ActivitySubmission.objects.create(activity=activity, user=request.user, evidence=s.validated_data.get("evidence", ""))
        Notification.objects.create(user=request.user, title="Activity submitted", body=f"Your submission for {activity.title} is under review.")
        return Response({"id": str(sub.id), "status": sub.status}, status=201)

class NotificationList(generics.ListAPIView):
    serializer_class = NotificationSerializer
    def get_queryset(self): return self.request.user.notifications.order_by("-created_at")[:100]

class ReferralList(APIView):
    def get(self, request):
        from .models import ReferralCommission
        referrals = User.objects.filter(referred_by=request.user).order_by("-date_joined")
        commissions = ReferralCommission.objects.filter(referrer=request.user).select_related("deposit")
        earned = {c.deposit.user_id: (c.amount, c.deposit.status) for c in commissions}
        return Response([{"id": str(u.pk), "email": u.email, "status": "Deposited" if u.pk in earned else "Joined", "commission": earned.get(u.pk, (0,))[0]} for u in referrals])

class ConfirmPhone(APIView):
    def post(self, request):
        phone = str(request.data.get("phone_number", "")).replace("+", "").replace(" ", "")
        if phone.startswith("0"): phone = "254" + phone[1:]
        if len(phone) != 12 or not phone.startswith("254"): return Response({"detail": "Invalid Kenyan phone number"}, status=400)
        request.user.phone_number = phone; request.user.phone_verified = False; request.user.save(update_fields=["phone_number", "phone_verified"])
        return Response({"phone_number": phone, "verified": False, "detail": "OTP provider is not configured"})

@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def daraja_callback(request):
    body = request.data.get("Body", {}).get("stkCallback", {})
    checkout, result = body.get("CheckoutRequestID", ""), str(body.get("ResultCode", ""))
    cb, created = PaymentCallback.objects.get_or_create(dedupe_key=checkout + ":" + result, defaults={"checkout_id": checkout, "payload": request.data})
    if not created and cb.processed: return Response({"ResultCode": 0, "ResultDesc": "Accepted"})
    dep = Deposit.objects.filter(checkout_id=checkout).first()
    finalized = False
    if not dep:
        FraudFlag.objects.create(category="unknown_payment_callback", details=f"No deposit matches checkout {checkout}")
        finalized = True
    elif result == "0":
        items = body.get("CallbackMetadata", {}).get("Item", [])
        fields = {item.get("Name"): item.get("Value") for item in items}
        try:
            amount = int(Decimal(str(fields.get("Amount"))) * 100); phone = str(fields.get("PhoneNumber", "")); receipt = str(fields.get("MpesaReceiptNumber", ""))
            if amount != dep.gross_amount or phone[-9:] != dep.phone_number[-9:] or not receipt: raise ValueError("Callback metadata mismatch")
            finalized = verify_stk_callback(dep, cb, receipt)
        except Exception as exc:
            FraudFlag.objects.create(user=dep.user, category="payment_callback_mismatch", details=str(exc))
            finalized = True
    else:
        Deposit.objects.filter(pk=dep.pk, status=Deposit.Status.PENDING).update(status=Deposit.Status.FAILED)
        Notification.objects.create(user=dep.user, title="Deposit failed", body="M-Pesa did not confirm your payment. You may try again.")
        finalized = True
    cb.processed = finalized; cb.save(update_fields=["processed"])
    return Response({"ResultCode": 0, "ResultDesc": "Accepted"})

def verify_stk_callback(dep, cb, receipt):
    import requests
    from .services import daraja_token
    host, token = daraja_token(); shortcode, passkey = os.getenv("DARAJA_SHORTCODE"), os.getenv("DARAJA_PASSKEY")
    stamp = timezone.localtime().strftime("%Y%m%d%H%M%S")
    password = base64.b64encode(f"{shortcode}{passkey}{stamp}".encode()).decode()
    res = requests.post(f"{host}/mpesa/stkpushquery/v1/query", headers={"Authorization": f"Bearer {token}"}, json={"BusinessShortCode": shortcode, "Password": password, "Timestamp": stamp, "CheckoutRequestID": dep.checkout_id}, timeout=15)
    res.raise_for_status(); result = res.json()
    if str(result.get("ResultCode")) == "0":
        with transaction.atomic():
            confirm_deposit(dep.pk, receipt, dep.gross_amount)
            cb.payload = {"verification": "confirmed", "receipt": receipt, "checkout_id": dep.checkout_id}; cb.save(update_fields=["payload"])
        return True
    return False

class AdminOverview(APIView):
    permission_classes = [permissions.IsAdminUser]
    def get(self, request):
        return Response({"users": User.objects.filter(is_staff=False).count(), "active_users": User.objects.filter(is_active=True, is_staff=False).count(), "locked_users": User.objects.filter(locked=True).count(), "deposits": Deposit.objects.filter(status="confirmed").aggregate(v=Sum("gross_amount"))["v"] or 0, "access_fees": Deposit.objects.filter(status="confirmed").aggregate(v=Sum("fee_amount"))["v"] or 0, "referral_commissions": LedgerEntry.objects.filter(account="user_referral").aggregate(v=Sum("credit"))["v"] or 0, "pending_withdrawals": Withdrawal.objects.filter(status__in=["pending", "under_review"]).count(), "withdrawals": Withdrawal.objects.count(), "flags": FraudFlag.objects.filter(resolved_at__isnull=True).count()})

class AdminWithdrawals(APIView):
    permission_classes = [permissions.IsAdminUser]
    def get(self, request):
        ws = Withdrawal.objects.select_related("user").order_by("created_at")
        return Response([{"id": str(w.pk), "user": w.user.email, "reference": w.reference, "amount": w.amount, "phone": w.phone_number, "status": w.status, "created_at": w.created_at} for w in ws])

class AdminWithdrawalDecision(APIView):
    permission_classes = [permissions.IsAdminUser]
    def post(self, request, withdrawal_id):
        try: w = decide_withdrawal(withdrawal_id, request.user, bool(request.data.get("approve")), str(request.data.get("reason", "")))
        except ValueError as exc: return Response({"detail": str(exc)}, status=400)
        return Response({"id": str(w.pk), "status": w.status})

class AdminUserList(APIView):
    permission_classes = [permissions.IsAdminUser]
    def get(self, request):
        users = User.objects.filter(is_staff=False, email__icontains=request.query_params.get("q", "")).order_by("-date_joined")[:200]
        return Response([{"id": str(u.pk), "email": u.email, "name": u.full_name, "locked": u.locked, "joined": u.date_joined} for u in users])

class AdminLockUser(APIView):
    permission_classes = [permissions.IsAdminUser]
    def post(self, request, user_id):
        user = User.objects.get(pk=user_id, is_staff=False); user.locked = bool(request.data.get("locked", True)); user.save(update_fields=["locked"])
        AdminAuditLog.objects.create(actor=request.user, action="user_lock_changed", target_type="user", target_id=str(user.pk), details={"locked": user.locked, "reason": str(request.data.get("reason", ""))})
        Notification.objects.create(user=user, title="Account status update", body="Your account was locked. Contact support to request a review." if user.locked else "Your account has been unlocked.")
        return Response({"locked": user.locked})

class AdminActivities(APIView):
    permission_classes = [permissions.IsAdminUser]
    def get(self, request): return Response(list(Activity.objects.order_by("-created_at").values("id", "title", "category", "reward", "budget_remaining", "active")))
    def post(self, request):
        d = request.data
        budget = int(Decimal(str(d["budget"])) * 100)
        if budget <= 0: return Response({"detail": "Activity budget must be positive"}, status=400)
        with transaction.atomic():
            revenue = LedgerEntry.objects.filter(account=LedgerEntry.Account.REVENUE).aggregate(d=Sum("debit"), c=Sum("credit"))
            revenue_available = (revenue["c"] or 0) - (revenue["d"] or 0)
            if budget > revenue_available: return Response({"detail": "Insufficient identifiable platform revenue to fund this activity"}, status=400)
            act = Activity.objects.create(title=d["title"], category=d["category"], description=d["description"], instructions=d["instructions"], reward=int(Decimal(str(d["reward"])) * 100), budget_remaining=budget, active=bool(d.get("active", False)), created_by=request.user)
            LedgerEntry.objects.bulk_create([LedgerEntry(reference=f"activity-fund:{act.pk}", account=LedgerEntry.Account.REVENUE, debit=budget, memo="Platform revenue allocated to activity budget"), LedgerEntry(reference=f"activity-fund:{act.pk}", account=LedgerEntry.Account.BUDGET, credit=budget, memo="Allocated funded activity budget")])
        AdminAuditLog.objects.create(actor=request.user, action="activity_created", target_type="activity", target_id=str(act.pk), details={"title": act.title})
        return Response({"id": act.pk}, status=201)

class AdminSubmissionDecision(APIView):
    permission_classes = [permissions.IsAdminUser]
    def post(self, request, submission_id):
        with transaction.atomic():
            sub = ActivitySubmission.objects.select_for_update().select_related("user", "activity").get(pk=submission_id)
            approve = bool(request.data.get("approve"))
            if sub.status in ["approved", "rejected"]: return Response({"detail": "Already reviewed"}, status=409)
            if approve:
                act = Activity.objects.select_for_update().get(pk=sub.activity_id)
                if act.budget_remaining < act.reward: return Response({"detail": "Activity budget is insufficient"}, status=400)
                if sub.user.locked: return Response({"detail": "User account is locked"}, status=400)
                act.budget_remaining -= act.reward; act.save(update_fields=["budget_remaining"])
                LedgerEntry.objects.bulk_create([LedgerEntry(reference=f"activity:{sub.pk}", user=None, account="activity_budget", debit=act.reward, memo="Activity reward expense"), LedgerEntry(reference=f"activity:{sub.pk}", user=sub.user, account="user_activity", credit=act.reward, memo="Approved activity reward")])
                sub.status = "approved"
            else: sub.status = "rejected"
            sub.review_note = str(request.data.get("reason", "")); sub.save(update_fields=["status", "review_note"])
            AdminAuditLog.objects.create(actor=request.user, action="activity_submission_reviewed", target_type="submission", target_id=str(sub.pk), details={"status": sub.status, "reason": sub.review_note})
            Notification.objects.create(user=sub.user, title="Activity submission update", body=f"Your submission for {sub.activity.title} was {sub.status}. {sub.review_note}".strip())
            return Response({"status": sub.status})

class AdminSettings(APIView):
    permission_classes = [permissions.IsAdminUser]
    def get(self, request): return Response(dict(PlatformSetting.objects.values_list("key", "value")))
    def patch(self, request):
        allowed = {"access_fee_percent", "referral_percent", "minimum_deposit_minor", "minimum_withdrawal_minor"}
        with transaction.atomic():
            for key, value in request.data.items():
                if key not in allowed: continue
                old = PlatformSetting.objects.filter(key=key).values_list("value", flat=True).first(); new = str(int(value))
                if key.endswith("percent") and not 0 <= int(new) <= 100: return Response({"detail": "Percent must be between 0 and 100"}, status=400)
                PlatformSetting.objects.update_or_create(key=key, defaults={"value": new, "updated_by": request.user})
                AdminAuditLog.objects.create(actor=request.user, action="setting_changed", target_type="platform_setting", target_id=key, details={"old": old, "new": new})
        return Response(dict(PlatformSetting.objects.values_list("key", "value")))
