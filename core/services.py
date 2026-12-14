import base64
import os
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from .models import (Deposit, LedgerEntry, ReferralCommission, Wallet, Withdrawal,
                     Activity, ActivitySubmission, FraudFlag, Notification, PlatformSetting)

def setting_percent(key, default):
    try:
        return int(PlatformSetting.objects.get(key=key).value)
    except (PlatformSetting.DoesNotExist, ValueError):
        return default

def account_balance(user, account):
    totals = LedgerEntry.objects.filter(user=user, account=account).aggregate(d=Sum("debit"), c=Sum("credit"))
    return (totals["c"] or 0) - (totals["d"] or 0)

def wallet_summary(user):
    now = timezone.now()
    # Maturity moves each deposit independently and posts once. This is safe to run on any wallet read.
    mature_deposits(user, now)
    return {
        "restricted": account_balance(user, LedgerEntry.Account.RESTRICTED),
        "available": account_balance(user, LedgerEntry.Account.AVAILABLE),
        "activity_earnings": account_balance(user, LedgerEntry.Account.ACTIVITY),
        "referral_earnings": account_balance(user, LedgerEntry.Account.REFERRAL),
        "pending_withdrawals": account_balance(user, LedgerEntry.Account.WITHDRAWAL),
        "pending_deposits": user.deposits.filter(status=Deposit.Status.PENDING).aggregate(v=Sum("gross_amount"))["v"] or 0,
        "total_deposited": user.deposits.filter(status=Deposit.Status.CONFIRMED).aggregate(v=Sum("gross_amount"))["v"] or 0,
        "fees": user.deposits.filter(status=Deposit.Status.CONFIRMED).aggregate(v=Sum("fee_amount"))["v"] or 0,
        "withdrawn": user.withdrawals.filter(status=Withdrawal.Status.COMPLETED).aggregate(v=Sum("amount"))["v"] or 0,
    }

@transaction.atomic
def mature_deposits(user=None, now=None):
    now = now or timezone.now()
    qs = Deposit.objects.select_for_update().filter(status=Deposit.Status.CONFIRMED, matures_at__lte=now)
    if user:
        qs = qs.filter(user=user)
    for deposit in qs:
        ref = f"mature:{deposit.reference}"
        if not LedgerEntry.objects.filter(reference=ref).exists():
            LedgerEntry.objects.bulk_create([
                LedgerEntry(reference=ref, user=deposit.user, account=LedgerEntry.Account.RESTRICTED,
                            debit=deposit.net_amount, memo="Deposit restriction matured"),
                LedgerEntry(reference=ref, user=deposit.user, account=LedgerEntry.Account.AVAILABLE,
                            credit=deposit.net_amount, memo="Deposit restriction matured"),
            ])
            Notification.objects.create(user=deposit.user, title="Deposit available", body=f"{deposit.net_amount / 100:,.2f} KSh from deposit {deposit.reference} is now available.")

@transaction.atomic
def confirm_deposit(deposit_id, receipt, paid_amount):
    deposit = Deposit.objects.select_for_update().select_related("user", "user__referred_by").get(pk=deposit_id)
    if deposit.status == Deposit.Status.CONFIRMED:
        return deposit, False
    if deposit.status != Deposit.Status.PENDING or int(paid_amount) != deposit.gross_amount:
        raise ValueError("Payment status or amount does not match the pending deposit")
    fee_pct = setting_percent("access_fee_percent", 12)
    commission_pct = setting_percent("referral_percent", 2)
    fee = int((Decimal(deposit.gross_amount) * fee_pct / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    net = deposit.gross_amount - fee
    now = timezone.now()
    deposit.status = Deposit.Status.CONFIRMED
    deposit.fee_amount = fee
    deposit.net_amount = net
    deposit.confirmed_at = now
    deposit.matures_at = now + timedelta(hours=72)
    deposit.mpesa_receipt = receipt
    deposit.save(update_fields=["status", "fee_amount", "net_amount", "confirmed_at", "matures_at", "mpesa_receipt", "updated_at"])
    # A successful STK payment confirms control of this MSISDN for future payout use.
    if deposit.user.phone_number != deposit.phone_number or not deposit.user.phone_verified:
        type(deposit.user).objects.filter(pk=deposit.user_id).update(phone_number=deposit.phone_number, phone_verified=True)
    ref = f"deposit:{deposit.reference}"
    LedgerEntry.objects.bulk_create([
        LedgerEntry(reference=ref, user=deposit.user, account=LedgerEntry.Account.CLEARING,
                    debit=deposit.gross_amount, memo="Confirmed M-Pesa deposit"),
        LedgerEntry(reference=ref, user=deposit.user, account=LedgerEntry.Account.RESTRICTED,
                    credit=net, memo="Deposit restricted for 72 hours"),
        LedgerEntry(reference=ref, user=None, account=LedgerEntry.Account.REVENUE,
                    credit=fee, memo="Platform access fee"),
    ])
    commission = 0
    if deposit.user.referred_by_id:
        commission = int((Decimal(deposit.gross_amount) * commission_pct / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        commission = min(commission, fee)
        if commission:
            ReferralCommission.objects.create(deposit=deposit, referrer=deposit.user.referred_by, amount=commission)
            LedgerEntry.objects.bulk_create([
                LedgerEntry(reference=f"commission:{deposit.reference}", user=None, account=LedgerEntry.Account.REVENUE,
                            debit=commission, memo="Referral commission allocated from access fee"),
                LedgerEntry(reference=f"commission:{deposit.reference}", user=deposit.user.referred_by,
                            account=LedgerEntry.Account.REFERRAL, credit=commission, memo="Referral commission"),
            ])
            Notification.objects.create(user=deposit.user.referred_by, title="Referral commission", body=f"You received {commission / 100:,.2f} KSh from a confirmed referral deposit.")
    Notification.objects.create(user=deposit.user, title="Deposit confirmed", body=f"Your {deposit.gross_amount / 100:,.2f} KSh deposit is confirmed. {net / 100:,.2f} KSh matures in 72 hours.")
    return deposit, True

@transaction.atomic
def request_withdrawal(user, amount, phone):
    if user.locked or user.withdrawals_suspended:
        raise ValueError("Withdrawals are unavailable for this account")
    if not user.email_verified or not user.phone_verified:
        raise ValueError("Verify your email and M-Pesa phone before withdrawing")
    normalized_phone = phone.replace("+", "").replace(" ", "")
    if normalized_phone.startswith("0"): normalized_phone = "254" + normalized_phone[1:]
    if normalized_phone != user.phone_number:
        raise ValueError("Withdrawal phone must match your verified M-Pesa number")
    minimum = int(PlatformSetting.objects.filter(key="minimum_withdrawal_minor").values_list("value", flat=True).first() or 10000)
    if amount < minimum:
        raise ValueError(f"Minimum withdrawal is KSh {minimum / 100:,.2f}")
    # Serialize requests for a given wallet by locking the wallet row.
    Wallet.objects.select_for_update().get(user=user)
    sources = [LedgerEntry.Account.AVAILABLE, LedgerEntry.Account.ACTIVITY, LedgerEntry.Account.REFERRAL]
    available = {account: max(0, account_balance(user, account)) for account in sources}
    if amount > sum(available.values()):
        raise ValueError("Insufficient available balance")
    withdrawal = Withdrawal.objects.create(user=user, reference=uuid.uuid4().hex[:20].upper(), amount=amount, phone_number=normalized_phone)
    remaining = amount
    reserve_entries = []
    for account in sources:
        portion = min(remaining, available[account])
        if portion:
            reserve_entries.append(LedgerEntry(reference=f"withdrawal:{withdrawal.reference}", user=user, account=account, debit=portion, memo="Funds reserved for withdrawal"))
            remaining -= portion
        if not remaining: break
    reserve_entries.append(LedgerEntry(reference=f"withdrawal:{withdrawal.reference}", user=user, account=LedgerEntry.Account.WITHDRAWAL, credit=amount, memo="Pending withdrawal reserve"))
    LedgerEntry.objects.bulk_create(reserve_entries)
    Notification.objects.create(user=user, title="Withdrawal requested", body=f"Your request for {amount / 100:,.2f} KSh is pending review.")
    return withdrawal

@transaction.atomic
def decide_withdrawal(withdrawal_id, actor, approve, reason=""):
    w = Withdrawal.objects.select_for_update().select_related("user").get(pk=withdrawal_id)
    if w.status not in [Withdrawal.Status.PENDING, Withdrawal.Status.REVIEW]:
        raise ValueError("This withdrawal has already been decided")
    if approve:
        # Approval reserves the payout for provider processing. Completion awaits a verified provider callback.
        w.status = Withdrawal.Status.APPROVED
    else:
        w.status = Withdrawal.Status.REJECTED
        reserved = LedgerEntry.objects.filter(reference=f"withdrawal:{w.reference}", debit__gt=0)
        release_entries = [LedgerEntry(reference=f"release:{w.reference}", user=w.user, account=row.account, credit=row.debit, memo="Rejected withdrawal reserve released") for row in reserved]
        release_entries.append(LedgerEntry(reference=f"release:{w.reference}", user=w.user, account=LedgerEntry.Account.WITHDRAWAL, debit=w.amount, memo="Rejected withdrawal reserve released"))
        LedgerEntry.objects.bulk_create(release_entries)
    w.decision_reason = reason
    w.save(update_fields=["status", "decision_reason", "updated_at"])
    from .models import AdminAuditLog
    AdminAuditLog.objects.create(actor=actor, action="withdrawal_" + w.status, target_type="withdrawal", target_id=str(w.pk), details={"reason": reason, "amount": w.amount})
    Notification.objects.create(user=w.user, title="Withdrawal update", body=f"Your withdrawal {w.reference} is {w.get_status_display().lower()}. {reason}".strip())
    return w

def daraja_token():
    import requests
    key, secret = os.getenv("DARAJA_CONSUMER_KEY"), os.getenv("DARAJA_CONSUMER_SECRET")
    if not key or not secret:
        raise RuntimeError("Daraja sandbox credentials are not configured")
    host = "https://sandbox.safaricom.co.ke" if os.getenv("DARAJA_ENV", "sandbox") == "sandbox" else "https://api.safaricom.co.ke"
    res = requests.get(f"{host}/oauth/v1/generate?grant_type=client_credentials", auth=(key, secret), timeout=15)
    res.raise_for_status()
    return host, res.json()["access_token"]

def stk_push(deposit):
    import requests
    host, token = daraja_token()
    shortcode, passkey, callback = os.getenv("DARAJA_SHORTCODE"), os.getenv("DARAJA_PASSKEY"), os.getenv("DARAJA_CALLBACK_URL")
    if not shortcode or not passkey or not callback:
        raise RuntimeError("Daraja shortcode, passkey, and callback URL are required")
    from datetime import datetime
    stamp = timezone.localtime().strftime("%Y%m%d%H%M%S")
    password = base64.b64encode(f"{shortcode}{passkey}{stamp}".encode()).decode()
    response = requests.post(f"{host}/mpesa/stkpush/v1/processrequest", headers={"Authorization": f"Bearer {token}"}, json={
        "BusinessShortCode": shortcode, "Password": password, "Timestamp": stamp, "TransactionType": "CustomerPayBillOnline",
        "Amount": max(1, deposit.gross_amount // 100), "PartyA": deposit.phone_number, "PartyB": shortcode,
        "PhoneNumber": deposit.phone_number, "CallBackURL": callback, "AccountReference": deposit.reference,
        "TransactionDesc": "Tawi wallet deposit",
    }, timeout=20)
    response.raise_for_status()
    data = response.json()
    if data.get("ResponseCode") != "0" or not data.get("CheckoutRequestID"):
        raise RuntimeError(data.get("ResponseDescription", "STK request was not accepted"))
    deposit.checkout_id = data["CheckoutRequestID"]
    deposit.save(update_fields=["checkout_id", "updated_at"])
    return {"message": data.get("CustomerMessage", "Check your phone to complete payment"), "reference": deposit.reference}
