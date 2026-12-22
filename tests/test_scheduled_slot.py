from datetime import datetime, timezone
import unittest

from scripts.check_scheduled_slot import covered_by, scheduled_slot


class ScheduledSlotTests(unittest.TestCase):
    def test_delayed_run_still_uses_its_own_cron_hour(self):
        start = int(datetime(2026, 12, 22, 4, 33, tzinfo=timezone.utc).timestamp()) * 1000
        late = '2026-12-22T09:00:00Z'
        self.assertEqual(scheduled_slot('33 4 * * *', late), start)
        self.assertNotEqual(scheduled_slot('33 8 * * *', late), start)
        self.assertIsNone(scheduled_slot('33 0 * * *', '2026-12-22T13:00:00Z'))

    def test_only_same_slot_successful_backup_covers_schedule(self):
        slot = 1797897600000
        backup = dict(id=12, event='workflow_dispatch', head_branch='main', status='completed',
                      conclusion='success', display_title=f'補跑郵戳同步 {slot}-example')
        self.assertEqual(covered_by([backup], slot), 12)
        self.assertIsNone(covered_by([backup], slot + 4 * 60 * 60 * 1000))
        self.assertIsNone(covered_by([dict(backup, conclusion='failure')], slot))
        self.assertIsNone(covered_by([dict(backup, status='in_progress')], slot))
        self.assertIsNone(covered_by([dict(backup, event='schedule')], slot))
