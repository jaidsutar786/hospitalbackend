from unittest.mock import Mock, patch

from django.db import OperationalError
from django.test import SimpleTestCase
from rest_framework.test import APIClient


class HealthCheckTests(SimpleTestCase):
    def setUp(self):
        self.client = APIClient()

    @patch('core.views.connection')
    def test_returns_healthy_when_database_query_succeeds(self, database):
        cursor = Mock()
        database.cursor.return_value.__enter__.return_value = cursor

        response = self.client.get('/api/health/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {'status': 'ok', 'database': 'connected'},
        )
        cursor.execute.assert_called_once_with('SELECT 1')

    @patch('core.views.connection')
    def test_returns_unavailable_when_database_query_fails(self, database):
        database.cursor.side_effect = OperationalError('database unavailable')

        with self.assertLogs('core.views', level='ERROR'):
            response = self.client.get('/api/health/')

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {'status': 'error', 'database': 'unavailable'},
        )
