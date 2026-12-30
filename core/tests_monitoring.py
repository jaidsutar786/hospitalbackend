from types import SimpleNamespace

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from core.monitoring import PrivacySafeApiMonitoringMiddleware


class PrivacySafeApiMonitoringTests(SimpleTestCase):
    def test_failed_auth_response_logs_route_and_status_without_request_data(self):
        request = RequestFactory().post(
            '/api/auth/login/',
            {'email': 'private@example.com', 'password': 'not-for-logs'},
        )
        request.resolver_match = SimpleNamespace(view_name='auth-login')
        middleware = PrivacySafeApiMonitoringMiddleware(
            lambda incoming: HttpResponse(status=401),
        )

        with self.assertLogs('core.monitoring', level='WARNING') as captured:
            response = middleware(request)

        self.assertEqual(response.status_code, 401)
        self.assertIn('route=auth-login', captured.output[0])
        self.assertNotIn('private@example.com', captured.output[0])
        self.assertNotIn('not-for-logs', captured.output[0])

    def test_unexpected_api_exception_logs_type_without_exception_message(self):
        request = RequestFactory().get('/api/patients/private-id/')
        request.resolver_match = SimpleNamespace(view_name='patient-detail')
        middleware = PrivacySafeApiMonitoringMiddleware(lambda incoming: HttpResponse())

        with self.assertLogs('core.monitoring', level='ERROR') as captured:
            middleware.process_exception(
                request,
                RuntimeError('patient diagnosis and account token'),
            )

        self.assertIn('exception_type=RuntimeError', captured.output[0])
        self.assertNotIn('patient diagnosis', captured.output[0])
        self.assertNotIn('account token', captured.output[0])
