import uuid
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q
from django.utils import timezone

class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=160)
    referral_code = models.CharField(max_length=16, unique=True, blank=True)
    referred_by = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="referrals")
    email_verified = models.BooleanField(default=False)
    phone_number = models.CharField(max_length=16, blank=True)
    phone_verified = models.BooleanField(default=False)
    locked = models.BooleanField(default=False)
    withdrawals_suspended = models.BooleanField(default=False)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["is_staff"], condition=Q(is_staff=True), name="one_master_admin")]
    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["username", "full_name"]

    def save(self, *args, **kwargs):
        if not self.referral_code:
            self.referral_code = uuid.uuid4().hex[:10].upper()
        if self.email:
            self.email = self.email.lower().strip()
        return super().save(*args, **kwargs)

class Wallet(models.Model):
    user = models.OneToOneField(User, primary_key=True, on_delete=models.PROTECT, related_name="wallet")
    created_at = models.DateTimeField(auto_now_add=True)

class Deposit(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        FAILED = "failed", "Failed"
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="deposits")
    reference = models.CharField(max_length=32, unique=True)
    checkout_id = models.CharField(max_length=128, blank=True, db_index=True)
    phone_number = models.CharField(max_length=16)
    gross_amount = models.PositiveBigIntegerField()
    fee_amount = models.PositiveBigIntegerField(default=0)
    net_amount = models.PositiveBigIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    matures_at = models.DateTimeField(null=True, blank=True)
    mpesa_receipt = models.CharField(max_length=32, blank=True, unique=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

class Withdrawal(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        REVIEW = "under_review", "Under Review"
        APPROVED = "approved", "Approved"
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        REJECTED = "rejected", "Rejected"
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="withdrawals")
    reference = models.CharField(max_length=32, unique=True)
    phone_number = models.CharField(max_length=16)
    amount = models.PositiveBigIntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    decision_reason = models.TextField(blank=True)
    provider_reference = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

class ImmutableLedgerQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise TypeError("Financial ledger entries are immutable")
    def delete(self):
        raise TypeError("Financial ledger entries are immutable")

class LedgerEntry(models.Model):
    class Account(models.TextChoices):
        CLEARING = "payment_clearing", "Payment clearing"
        RESTRICTED = "user_restricted", "User restricted liability"
        AVAILABLE = "user_available", "User available liability"
        ACTIVITY = "user_activity", "User activity liability"
        REFERRAL = "user_referral", "User referral liability"
        WITHDRAWAL = "withdrawal_reserve", "Withdrawal reserve"
        REVENUE = "platform_revenue", "Platform revenue"
        BUDGET = "activity_budget", "Activity budget"
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reference = models.CharField(max_length=64, db_index=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT)
    account = models.CharField(max_length=32, choices=Account.choices)
    debit = models.PositiveBigIntegerField(default=0)
    credit = models.PositiveBigIntegerField(default=0)
    memo = models.CharField(max_length=240)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    objects = ImmutableLedgerQuerySet.as_manager()
    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.CheckConstraint(condition=(Q(debit__gt=0, credit=0) | Q(credit__gt=0, debit=0)), name="ledger_one_sided_positive")]
    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise TypeError("Financial ledger entries are immutable")
        return super().save(*args, **kwargs)
    def delete(self, *args, **kwargs):
        raise TypeError("Financial ledger entries are immutable")

class ReferralCommission(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    deposit = models.OneToOneField(Deposit, on_delete=models.PROTECT, related_name="commission")
    referrer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="commissions")
    amount = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

class PaymentCallback(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dedupe_key = models.CharField(max_length=160, unique=True)
    checkout_id = models.CharField(max_length=128, blank=True, db_index=True)
    payload = models.JSONField()
    processed = models.BooleanField(default=False)
    received_at = models.DateTimeField(auto_now_add=True)

class PlatformSetting(models.Model):
    key = models.CharField(max_length=64, unique=True)
    value = models.CharField(max_length=120)
    updated_by = models.ForeignKey(User, null=True, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)

class Activity(models.Model):
    class Category(models.TextChoices):
        TASK = "task", "Paid task"
        AD = "advertisement", "Advertisement"
        SURVEY = "survey", "Survey"
        PROMOTION = "promotion", "Promotion"
        SALES = "sales", "Sales"
        SPECIAL = "special", "Special"
    title = models.CharField(max_length=160)
    category = models.CharField(max_length=20, choices=Category.choices)
    description = models.TextField()
    instructions = models.TextField()
    reward = models.PositiveBigIntegerField()
    budget_remaining = models.PositiveBigIntegerField()
    deadline = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=False)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

class ActivitySubmission(models.Model):
    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        REVIEW = "under_review", "Under Review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    activity = models.ForeignKey(Activity, on_delete=models.PROTECT, related_name="submissions")
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="activity_submissions")
    evidence = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED)
    review_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    title = models.CharField(max_length=160)
    body = models.TextField()
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

class FraudFlag(models.Model):
    user = models.ForeignKey(User, null=True, on_delete=models.PROTECT)
    category = models.CharField(max_length=48)
    details = models.TextField()
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

class AdminAuditLog(models.Model):
    actor = models.ForeignKey(User, on_delete=models.PROTECT)
    action = models.CharField(max_length=64)
    target_type = models.CharField(max_length=64)
    target_id = models.CharField(max_length=64)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
