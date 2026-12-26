"""The decisions endpoint is experimental and has broken twice under the
tank: first the criteria shape, then (2026-11-12) it rejected EVERY model id
while the same slugs kept answering on /v1/chat/completions. These tests pin
the two fixes: criteria normalization keeps every call site's option list,
and the chat-completions fallback parses a reply or yields NO choice (fail
closed, never a fabricated option)."""
import os
import sys
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve  # noqa: E402


class NormalizeCriteria(unittest.TestCase):
    def test_both_item_shapes_and_bare_strings(self):
        q = serve._normalize_decision_questions(
            {'choice': {'type': 'choice', 'instructions': 'i',
                        'criteria': [{'name': 'approve', 'criteria': 'yes'},
                                     {'id': 'deny', 'description': 'no'},
                                     'plain']}})
        self.assertEqual(q['choice']['criteria'],
                         {'approve': 'yes', 'deny': 'no', 'plain': 'plain'})

    def test_record_passes_through(self):
        q = serve._normalize_decision_questions(
            {'choice': {'type': 'choice', 'instructions': 'i',
                        'criteria': {'a': 'b'}}})
        self.assertEqual(q['choice']['criteria'], {'a': 'b'})

    def test_private_keys_stripped(self):
        q = serve._normalize_decision_questions(
            {'choice': {'type': 'choice', 'instructions': 'i', 'criteria': {}},
             '_kind': 'cmd_allow'})
        self.assertNotIn('_kind', q)

    def test_empty_record_never_hides_real_options(self):
        # The 2026-11-12 root cause: {name, criteria} items produced an EMPTY
        # record, so every decision went out offering zero options.
        q = serve._normalize_decision_questions(
            {'choice': {'type': 'choice', 'instructions': 'i',
                        'criteria': [{'name': 'approve', 'criteria': 'y'}]}})
        self.assertEqual(q['choice']['criteria'], {'approve': 'y'})


class ChatFallbackParse(unittest.TestCase):
    QUESTIONS = {'choice': {'type': 'choice', 'instructions': 'i',
                            'criteria': [{'name': 'approve', 'criteria': 'y'},
                                         {'name': 'reject', 'criteria': 'n'}]}}

    def _fallback(self, text):
        data = {'choices': [{'message': {'content': text}}], 'usage': {'cost': 0.001}}
        # The transport is the shared chat caller (it expands freepool band
        # tokens and carries the pool's fallback machinery) -- pin it so the
        # parse tests stay offline.
        with unittest.mock.patch.object(serve, '_call_openrouter_once_sync',
                                        return_value=data):
            return serve._decision_via_chat_completions(
                'm', {'messages': [], 'signals': {}}, self.QUESTIONS)

    def test_freepool_band_token_goes_through_the_shared_chat_transport(self):
        data = {'choices': [{'message': {'content': 'approve'}}], 'usage': {'cost': 0.0}}
        with unittest.mock.patch.object(serve, '_call_openrouter_once_sync',
                                        return_value=data) as chat:
            out = serve._decision_via_chat_completions(
                '@freepool:low:gemini-free', {'messages': [], 'signals': {}}, self.QUESTIONS)
        self.assertEqual(chat.call_args[0][0], '@freepool:low:gemini-free')
        self.assertEqual(out['answers']['choice']['choice'], 'approve')

    def test_exact_name_parsed_with_confidence(self):
        out = self._fallback('{"choice": "approve", "confidence": 0.9}')
        self.assertEqual(out['answers']['choice']['choice'], 'approve')
        self.assertEqual(out['answers']['choice']['confidence'], 0.9)
        self.assertEqual(out['usage']['cost'], 0.001)

    def test_paraphrased_choice_is_dropped_not_fabricated(self):
        out = self._fallback('{"choice": "Yes", "confidence": 1.0}')
        self.assertEqual(out['answers']['choice'], {})

    def test_bare_option_name_reply_matches(self):
        out = self._fallback('approve')
        self.assertEqual(out['answers']['choice']['choice'], 'approve')

    def test_garbage_reply_is_empty(self):
        out = self._fallback('I cannot decide')
        self.assertEqual(out['answers']['choice'], {})

    def test_json_embedded_in_prose_is_found(self):
        out = self._fallback('My pick: {"choice": "reject", "confidence": 0.6} thanks')
        self.assertEqual(out['answers']['choice']['choice'], 'reject')

    def _fallback_message(self, message):
        data = {'choices': [{'message': message}], 'usage': {'cost': 0.0}}
        with unittest.mock.patch.object(serve, '_call_openrouter_once_sync',
                                        return_value=data):
            return serve._decision_via_chat_completions(
                'm', {'messages': [], 'signals': {}}, self.QUESTIONS)

    def test_stop_with_reasoning_only_is_an_answer_not_a_failure(self):
        # 2026-12-25: reasoning models return content:null with the whole
        # reply in the reasoning field; the decision path must fall back to
        # it or a healthy leg counts as an outage and trips the breaker.
        out = self._fallback_message({
            'content': None,
            'reasoning': 'Let me decide. {"choice": "approve", "confidence": 0.8}'})
        self.assertEqual(out['answers']['choice']['choice'], 'approve')
        self.assertEqual(out['answers']['choice']['confidence'], 0.8)

    def test_reasoning_content_fallback_shape(self):
        out = self._fallback_message({
            'content': '', 'reasoning_content': 'approve'})
        self.assertEqual(out['answers']['choice']['choice'], 'approve')

    def test_reasoning_details_fallback_shape(self):
        out = self._fallback_message({
            'content': None,
            'reasoning_details': [{'type': 'reasoning.text', 'text': 'reject'}]})
        self.assertEqual(out['answers']['choice']['choice'], 'reject')

    def test_empty_reply_without_reasoning_still_fails_closed(self):
        out = self._fallback_message({'content': '', 'reasoning': ''})
        self.assertEqual(out['answers']['choice'], {})

    def test_reasoning_without_a_parseable_choice_fails_closed(self):
        # The fallback widens where the text comes from, never what counts
        # as an answer: reasoning prose without an exact option name is
        # still no decision.
        out = self._fallback_message({
            'content': None, 'reasoning': 'I thought about it at length.'})
        self.assertEqual(out['answers']['choice'], {})


if __name__ == '__main__':
    unittest.main()