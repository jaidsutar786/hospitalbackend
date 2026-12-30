from django.urls import path

from core.views import (
    CurrentAccountView,
    HospitalApplicationView,
    LoginView,
    LogoutView,
    MyHospitalMembershipsView,
    PlatformHospitalActionView,
    PlatformHospitalListView,
    PlatformOverviewView,
    PlatformUserListView,
    RefreshAccessTokenView,
    RegisterView,
    health_check,
    password_reset_confirm,
    password_reset_request,
)
from core.staff_views import (
    SelectHospitalView,
    StaffDetailView,
    StaffInvitationAcceptView,
    StaffInvitationActionView,
    StaffInvitationListView,
    StaffView,
)
from core.hospital_views import HospitalLogoView
from core.dashboard_views import HospitalDashboardSummaryView
from core.patient_views import PatientDetailView, PatientListCreateView
from core.visit_views import (
    HospitalDoctorListView,
    HospitalVisitListCreateView,
    PatientVisitHistoryView,
    VisitDetailView,
)
from core.prescription_views import (
    PrescriptionDetailView,
    PrescriptionListCreateView,
    PrescriptionMedicineSearchView,
)
from core.offline_views import OfflineSyncView
from core.document_views import PatientDocumentDownloadView, PatientDocumentListCreateView

urlpatterns = [
    path('health/', health_check, name='health-check'),
    path('dashboard/summary/', HospitalDashboardSummaryView.as_view(), name='dashboard-summary'),
    path('patients/', PatientListCreateView.as_view(), name='patient-list'),
    path('patients/<uuid:patient_id>/', PatientDetailView.as_view(), name='patient-detail'),
    path('patients/<uuid:patient_id>/history/', PatientVisitHistoryView.as_view(), name='patient-history'),
    path(
        'patients/<uuid:patient_id>/documents/',
        PatientDocumentListCreateView.as_view(),
        name='patient-documents',
    ),
    path(
        'patient-documents/<uuid:document_id>/download/',
        PatientDocumentDownloadView.as_view(),
        name='patient-document-download',
    ),
    path('offline/sync/', OfflineSyncView.as_view(), name='offline-sync'),
    path('visits/', HospitalVisitListCreateView.as_view(), name='visit-list'),
    path('visits/doctors/', HospitalDoctorListView.as_view(), name='visit-doctors'),
    path('visits/<uuid:visit_id>/', VisitDetailView.as_view(), name='visit-detail'),
    path('prescriptions/', PrescriptionListCreateView.as_view(), name='prescription-list'),
    path(
        'prescriptions/medicines/',
        PrescriptionMedicineSearchView.as_view(),
        name='prescription-medicine-search',
    ),
    path(
        'prescriptions/<uuid:prescription_id>/',
        PrescriptionDetailView.as_view(),
        name='prescription-detail',
    ),
    path('auth/register/', RegisterView.as_view(), name='auth-register'),
    path('auth/login/', LoginView.as_view(), name='auth-login'),
    path('auth/token/refresh/', RefreshAccessTokenView.as_view(), name='token-refresh'),
    path('auth/logout/', LogoutView.as_view(), name='auth-logout'),
    path('auth/me/', CurrentAccountView.as_view(), name='current-account'),
    path('hospitals/my-memberships/', MyHospitalMembershipsView.as_view(), name='my-hospital-memberships'),
    path('hospitals/current/logo/', HospitalLogoView.as_view(), name='hospital-logo'),
    path('hospitals/select/', SelectHospitalView.as_view(), name='select-hospital'),
    path('staff/', StaffView.as_view(), name='staff'),
    path('staff/<uuid:membership_id>/', StaffDetailView.as_view(), name='staff-detail'),
    path('staff/invitations/', StaffInvitationListView.as_view(), name='staff-invitations'),
    path('staff/invitations/action/', StaffInvitationActionView.as_view(), name='staff-invitation-action'),
    path('staff/invitations/accept/', StaffInvitationAcceptView.as_view(), name='staff-invitation-accept'),
    path('auth/password-reset/', password_reset_request, name='password-reset'),
    path(
        'auth/password-reset/confirm/',
        password_reset_confirm,
        name='password-reset-confirm',
    ),
    path('hospitals/applications/', HospitalApplicationView.as_view(), name='hospital-applications'),
    path('platform/overview/', PlatformOverviewView.as_view(), name='platform-overview'),
    path('platform/hospitals/', PlatformHospitalListView.as_view(), name='platform-hospitals'),
    path(
        'platform/hospitals/<uuid:hospital_id>/action/',
        PlatformHospitalActionView.as_view(),
        name='platform-hospital-action',
    ),
    path('platform/users/', PlatformUserListView.as_view(), name='platform-users'),
    path(
        'platform/users/<uuid:profile_id>/',
        PlatformUserListView.as_view(),
        name='platform-user-detail',
    ),
]
