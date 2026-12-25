import unittest
from types import SimpleNamespace


class FeatureSettings(unittest.TestCase):
    def test_stale_tabs_patch_only_the_changed_key(self):
        from pathlib import Path
        source = Path('src/lib/components/chat/Settings/Fork.svelte').read_text()
        self.assertNotIn('...$settings.fork', source)

    def test_defaults_and_independent_switches(self):
        from open_webui.utils.fork_settings import fork_enabled

        for key in ('enhancedQueue', 'twoStageTitles', 'sidebarActivity', 'serverDrafts'):
            self.assertTrue(fork_enabled(SimpleNamespace(settings=None), key))
            user = SimpleNamespace(settings=SimpleNamespace(ui={'fork': {key: False}}))
            self.assertFalse(fork_enabled(user, key))
            self.assertTrue(fork_enabled(user, 'chatPin'))
