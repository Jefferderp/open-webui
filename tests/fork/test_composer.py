from pathlib import Path
import re
import unittest


class ComposerTests(unittest.TestCase):
    def test_draft_rejection_stops_flush(self):
        source = Path('src/lib/components/chat/Chat.svelte').read_text()
        flush = source.split('const processNextInQueue =')[1].split('const usesBackendQueue')[0]
        retry = source.split('const sendQueuedMessageNow =')[1].split('const editQueuedMessage')[0]
        for block in (flush, retry):
            self.assertTrue("'rejected'" in block and "'deferred'" in block and 'error: String(error)' in block)

    def test_no_composer_batching(self):
        source = Path('src/lib/components/chat/Chat.svelte').read_text()
        self.assertIn('if (enhancedQueue || embedded || boundary === 0)', source)

    def test_escape_does_not_stop_generation(self):
        source = Path('src/lib/components/chat/MessageInput.svelte').read_text()
        self.assertFalse(re.search(r"key === 'Escape'\)\s*\{\s*stopResponse", source))
        self.assertIn("e.key === 'Escape' && $settings?.fork?.ignoreEscape === false", source)
        self.assertIn('stopResponse();', source)  # The Stop button still works.
