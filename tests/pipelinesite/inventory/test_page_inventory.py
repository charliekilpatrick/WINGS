import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from manager.st123.inventory import page_inventory_payload


class PageInventoryPayloadTests(SimpleTestCase):
    def test_cached_rows_return_while_download_is_still_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            status = root / '.pipelinesite'
            status.mkdir()
            payload = {
                'images': [{'filename': 'a_flc.fits', 'filter': 'F814W'}],
                'n_images': 1,
                'catalogs': [],
                'mosaics': [],
                'stamp': {'stale': True},
            }
            (status / 'page_inventory.json').write_text(json.dumps(payload))
            with patch(
                'manager.st123.inventory.live_stage_keys',
                return_value={'download'},
            ), patch(
                'manager.st123.inventory._schedule_page_inventory_refresh',
            ) as refresh:
                body = page_inventory_payload(root)
            self.assertEqual(body['images'][0]['filename'], 'a_flc.fits')
            self.assertTrue(body['pending'])
            self.assertNotIn('stamp', body)
            refresh.assert_called_once()

    def test_fresh_cache_does_not_refresh_when_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            status = root / '.pipelinesite'
            status.mkdir()
            payload = {
                'images': [],
                'n_images': 0,
                'stamp': {
                    'ended_at': None,
                    'state': None,
                    'n_images': None,
                    'status_mtime': 0.0,
                },
            }
            (status / 'page_inventory.json').write_text(json.dumps(payload))
            with patch(
                'manager.st123.inventory.live_stage_keys',
                return_value=set(),
            ), patch(
                'manager.st123.inventory._schedule_page_inventory_refresh',
            ) as refresh:
                body = page_inventory_payload(root)
            self.assertFalse(body['pending'])
            refresh.assert_not_called()
