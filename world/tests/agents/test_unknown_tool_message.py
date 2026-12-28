"""The unknown-tool error a model can recover from (2026-12-28): name the
closest real tool (typo-level hallucination is the common failure) and list
the full menu, so the model never reconstructs its schema list from memory."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class UnknownToolMessage(unittest.TestCase):
    def _msg(self, name, offered):
        import content
        return content._unknown_tool_message(name, offered)

    def test_close_match_is_named_and_menu_listed(self):
        msg = self._msg('execute_scripte', ['delegate', 'execute_script', 'live_read'])
        self.assertIn("unknown tool 'execute_scripte'", msg)
        self.assertIn('Nothing was executed', msg)
        self.assertIn("Closest valid tool: 'execute_script'", msg)
        self.assertIn('Valid tools in this conversation: '
                      'delegate, execute_script, live_read.', msg)

    def test_no_close_match_still_lists_the_menu(self):
        msg = self._msg('zzzzzz', ['execute_script', 'live_read'])
        self.assertNotIn('Closest', msg)
        self.assertIn('Valid tools in this conversation: '
                      'execute_script, live_read.', msg)

    def test_empty_offered_keeps_the_plain_error(self):
        self.assertEqual(self._msg('x', []), 'unknown tool x')
        self.assertEqual(self._msg('x', None), 'unknown tool x')


if __name__ == '__main__':
    unittest.main()
