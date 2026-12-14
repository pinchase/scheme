from django.urls import path
from . import views

urlpatterns = [
    path("health/", views.health),
    path("auth/register/", views.RegisterView.as_view()), path("auth/verify-email/", views.VerifyEmailView.as_view()),
    path("auth/password-reset/", views.PasswordResetRequest.as_view()), path("auth/password-reset/confirm/", views.PasswordResetConfirm.as_view()),
    path("profile/", views.ProfileView.as_view()), path("profile/password/", views.PasswordChangeView.as_view()), path("profile/phone/", views.ConfirmPhone.as_view()),
    path("wallet/", views.WalletView.as_view()), path("transactions/", views.TransactionView.as_view()),
    path("deposits/", views.DepositView.as_view()), path("withdrawals/", views.WithdrawalView.as_view()),
    path("activities/", views.ActivityList.as_view()), path("activities/<int:activity_id>/submit/", views.SubmitActivity.as_view()),
    path("notifications/", views.NotificationList.as_view()), path("daraja/callback/", views.daraja_callback),
    path("referrals/", views.ReferralList.as_view()),
    path("admin/overview/", views.AdminOverview.as_view()), path("admin/users/", views.AdminUserList.as_view()),
    path("admin/users/<uuid:user_id>/lock/", views.AdminLockUser.as_view()), path("admin/withdrawals/", views.AdminWithdrawals.as_view()),
    path("admin/withdrawals/<uuid:withdrawal_id>/decision/", views.AdminWithdrawalDecision.as_view()),
    path("admin/activities/", views.AdminActivities.as_view()), path("admin/submissions/<uuid:submission_id>/decision/", views.AdminSubmissionDecision.as_view()),
    path("admin/settings/", views.AdminSettings.as_view()),
]
