import logging

from django.utils.deprecation import MiddlewareMixin

logger = logging.getLogger('core.monitoring')


class PrivacySafeApiMonitoringMiddleware(MiddlewareMixin):
    def process_response(self, request, response):
        if request.path.startswith('/api/') and response.status_code >= 400:
            route = getattr(request.resolver_match, 'view_name', None) or 'unresolved'
            logger.warning(
                'API request failed method=%s route=%s status=%s',
                request.method,
                route,
                response.status_code,
            )
        return response

    def process_exception(self, request, exception):
        if request.path.startswith('/api/'):
            route = getattr(request.resolver_match, 'view_name', None) or 'unresolved'
            logger.error(
                'API request raised method=%s route=%s exception_type=%s',
                request.method,
                route,
                type(exception).__name__,
            )
        return None
