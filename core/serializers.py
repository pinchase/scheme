from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from .models import User, LedgerEntry, Notification, Activity

class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, validators=[validate_password])
    referral_code = serializers.CharField(write_only=True, required=False, allow_blank=True)
    class Meta:
        model = User
        fields = ["id", "full_name", "email", "password", "referral_code"]
        read_only_fields = ["id"]
    def create(self, data):
        code = data.pop("referral_code", "").strip().upper()
        referrer = User.objects.filter(referral_code=code).first() if code else None
        user = User.objects.create_user(username=data["email"], email=data["email"], full_name=data["full_name"], password=data["password"], referred_by=referrer)
        from django.core import signing
        from django.core.mail import send_mail
        token = signing.dumps({"uid": str(user.pk)}, salt="email-verify")
        origin = __import__("os").getenv("FRONTEND_ORIGIN", "http://localhost:5173")
        send_mail("Verify your Tawi account", f"Open this link to verify your account: {origin}/?verify={token}", None, [user.email], fail_silently=True)
        return user

class ProfileSerializer(serializers.ModelSerializer):
    is_admin = serializers.BooleanField(source="is_staff", read_only=True)
    class Meta:
        model = User
        fields = ["id", "full_name", "email", "phone_number", "phone_verified", "email_verified", "referral_code", "locked", "withdrawals_suspended", "is_admin"]
        read_only_fields = ["id", "email", "phone_verified", "email_verified", "referral_code", "locked", "withdrawals_suspended"]

class DepositSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=1)
    phone_number = serializers.CharField(max_length=16)

class WithdrawalSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=1)
    phone_number = serializers.CharField(max_length=16)

class ActivitySerializer(serializers.ModelSerializer):
    reward = serializers.SerializerMethodField()
    class Meta:
        model = Activity
        fields = ["id", "title", "category", "description", "instructions", "reward", "deadline"]
    def get_reward(self, obj): return f"{obj.reward / 100:.2f}"

class SubmissionSerializer(serializers.Serializer):
    evidence = serializers.CharField(required=False, allow_blank=True)

class TransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = LedgerEntry
        fields = ["id", "reference", "account", "debit", "credit", "memo", "created_at"]

class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ["id", "title", "body", "read_at", "created_at"]
