"""Provenance gate for plain research cards (task-2208 class).

A research card completed 112 seconds after assignment with a 12-source
"Verified" report written from model memory -- zero fetches before the write,
the file only ever living in the agent's sandbox. The old gate accepted it on
a non-empty note alone. The gate now requires a trusted-Library artifact that
cites a URL actually fetched in-task, with an explicit escape for honest
inability (task-2193's credential-refusal report must keep completing).

Hermetic: DB + library redirected to a throwaway temp dir (the pattern every
other sim test uses) so log_action writes and file checks are harmless.
"""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import serve
import sim


def _research_task(**over):
    task = {
        'id': 'task-9001',
        'title': 'research card',
        'taskType': 'research',
        'assignedTo': 'tester',
        'createdAt': int(time.time() * 1000) - 120000,
        'note': 'Spiked "research card": see the Library entry.',
        'status': 'working',
    }
    task.update(over)
    return task


class ProvenanceGateBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='think-tank-provenance-test-')
        self._cm = unittest.mock.patch.multiple(
            serve,
            DB_PATH=os.path.join(self.tmp, 'test.db'),
            THINK_TANK_DIR=self.tmp,
            AGENTS_DIR=os.path.join(self.tmp, 'agents'),
            LIBRARY_DIR=os.path.join(self.tmp, 'library'),
            PASSPORT_PATH=os.path.join(self.tmp, 'library', '.passport.json'),
        )
        self._cm.start()
        serve.init_db()
        os.makedirs(os.path.join(self.tmp, 'library', 'reports'), exist_ok=True)

    def tearDown(self):
        self._cm.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def log_fetch(self, action='browse', url='https://example.test/source'):
        conn = sqlite3.connect(serve.DB_PATH)
        conn.execute(
            'INSERT INTO action_log (ts, agent_id, action, details) VALUES (?,?,?,?)',
            (int(time.time()), 'tester', action,
             f'{{"url": "{url}", "purpose": "research"}}'))
        conn.commit()
        conn.close()

    def write_artifact(self, rel, text):
        path = os.path.join(serve.LIBRARY_DIR, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(text)
        return rel


class TestProvenanceGate(ProvenanceGateBase):
    def test_note_only_research_card_refused(self):
        """The task-2208 hole: note-only completion with no artifact at all."""
        task = _research_task()
        self.assertFalse(sim._completion_has_evidence({}, task))
        gap = sim._completion_evidence_gap(task)
        self.assertIn('no Library artifact', gap)

    def test_artifact_citing_fetched_url_passes(self):
        rel = self.write_artifact(
            'reports/survey.md',
            '# Survey\nSource: https://example.test/source says the plan is funded.\n')
        self.log_fetch('browse', 'https://example.test/source')
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_artifact_with_unfetched_citations_refused(self):
        """Fetches happened, but the report cites none of them: the report is
        not anchored to the work that produced it."""
        rel = self.write_artifact(
            'reports/survey.md',
            '# Survey\n1. Source: Transit Weekly -- Basis: Verified. '
            '2. Source: City planning blog -- Basis: Verified.\n')
        self.log_fetch('browse', 'https://example.test/source')
        task = _research_task(libraryPath=rel)
        self.assertFalse(sim._completion_has_evidence({}, task))
        gap = sim._completion_evidence_gap(task)
        self.assertIn('cites no source', gap)

    def test_zero_fetch_research_refused(self):
        """No artifact AND no fetch events at all."""
        rel = self.write_artifact('reports/empty.md', 'Nothing to report.\n')
        task = _research_task(libraryPath=rel)
        self.assertFalse(sim._completion_has_evidence({}, task))
        gap = sim._completion_evidence_gap(task)
        self.assertIn('no fetch evidence', gap)

    def test_free_lane_searches_count_as_fetch_evidence(self):
        """The free search lanes (searxng_search / free_source_search) log
        their RESULT urls in the action row, so a report citing them is
        anchored exactly like a browse fetch (live 2026-11-30: task-36967
        died on "no fetch evidence" despite 15 real free-lane searches)."""
        rel = self.write_artifact(
            'reports/survey.md',
            '# Survey\nSandflow dataset card: '
            'https://huggingface.co/datasets/Sandflow/sand3d-objaverse '
            'lists the CC BY 4.0 credit.\n')
        self.log_fetch('searxng_search',
                       'https://huggingface.co/datasets/Sandflow/sand3d-objaverse')
        self.log_fetch('free_source_search',
                       'http://arxiv.org/abs/2411.04954v3')
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))


    def test_honest_refusal_artifact_passes_without_fetches(self):
        """The task-2193 escape: the artifact records WHY nothing was fetched."""
        rel = self.write_artifact(
            'reports/refusal.md',
            '# Sweep result\nAnswer: unknown. api_call was refused: '
            'credential tomtom_api_key is not active (status: removed). '
            'Needs player approval.\n')
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_search_web_counts_as_fetch(self):
        rel = self.write_artifact(
            'reports/survey.md',
            '# Survey\nPer https://example.test/source the corridor opens in 2027.\n')
        self.log_fetch('search_web', 'https://example.test/source')
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_browser_act_counts_as_fetch(self):
        # 2026-11-19: the sandbox lane logs navigations as browser_act, not
        # browse -- ben fetched dozens of ideabrowser pages for BEN-152 and
        # the gate still refused the completion because only the legacy
        # 'browse' kind was counted.
        rel = self.write_artifact(
            'reports/survey.md',
            '# Survey\nPer https://example.test/source the corridor opens in 2027.\n')
        self.log_fetch('browser_act', 'https://example.test/source')
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_x_search_counts_as_fetch(self):
        rel = self.write_artifact(
            'reports/survey.md',
            '# Survey\nPer https://example.test/source the corridor opens in 2027.\n')
        self.log_fetch('x_search', 'https://example.test/source')
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_library_reads_count_as_internal_provenance(self):
        """Internal desk work (a delegated triage over Library records, a
        delivery-status check) legitimately fetches NOTHING external; its
        provenance is observed Library reads in-task (live 2026-11-30:
        maya's delegated Writers' Room triage and the weatherstation
        delivery check were refused with zero fetches -- Library-only by
        contract)."""
        rel = self.write_artifact(
            'reports/triage.md',
            '# Triage\nChecked library/archive spike 1796...; verdict: '
            'two cards need contract fixes.\n')
        conn = sqlite3.connect(serve.DB_PATH)
        conn.execute(
            'INSERT INTO action_log (ts, agent_id, action, details) VALUES (?,?,?,?)',
            (int(time.time()), 'tester', 'search_library',
             '{"query": "writers room contracts", "matches": 3}'))
        conn.execute(
            'INSERT INTO action_log (ts, agent_id, action, details) VALUES (?,?,?,?)',
            (int(time.time()), 'tester', 'read_library_file',
             '{"path": "archive/1796067789097-spike-task-37229.md", "found": true}'))
        conn.commit()
        conn.close()
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_zero_fetch_zero_read_report_still_refused(self):
        """No fetches AND no Library reads: the memory-written report hole."""
        rel = self.write_artifact('reports/empty.md', 'Nothing to report.\n')
        task = _research_task(libraryPath=rel)
        self.assertFalse(sim._completion_has_evidence({}, task))
        gap = sim._completion_evidence_gap(task)
        self.assertIn('no fetch evidence', gap)

    def test_gate_env_disable(self):
        rel = self.write_artifact('reports/whatever.md', 'claims without sources')
        task = _research_task()
        with unittest.mock.patch.object(serve, '_load_env',
                                        return_value={'COMPLETION_PROVENANCE_GATE': '0'}):
            self.assertTrue(sim._completion_has_evidence({}, task))

    def test_distill_and_standing_research_keep_note_contract(self):
        """Distill (wiki) and standing research-topic cards keep the old
        note-only contract -- the gate narrows to plain research cards."""
        distill = _research_task(distill={'topic': 'x'})
        self.assertTrue(sim._completion_has_evidence({}, distill))
        standing = _research_task(research={'topicId': 't1'})
        self.assertTrue(sim._completion_has_evidence({}, standing))

    def test_wiki_page_still_counts(self):
        task = _research_task(wikiPage='wiki/some-page')
        self.assertTrue(sim._completion_has_evidence({}, task))


def _spike_task(**over):
    task = {
        'id': 'task-9102',
        'title': 'spike card',
        'taskType': 'spike',
        'assignedTo': 'tester',
        'createdAt': int(time.time() * 1000) - 120000,
        'note': 'Spiked "spike card": see the Library entry.',
        'status': 'working',
    }
    task.update(over)
    return task


class TestSpikeReportProvenance(ProvenanceGateBase):
    """The spike/report lane inherits the research-lane provenance rule
    (2026-11-19): the sweep's batch evaluators closed as done with
    "premise rejected" reports written from search snippets while the real
    index sat unread. An artifact that claims the work is impossible must
    show in-task fetch attempts or record the concrete refusal."""

    def test_spike_with_fetched_citation_passes(self):
        rel = self.write_artifact(
            'spikes/eval.md',
            '# Evaluation\nVerdict: feasible. Source https://example.test/source '
            'shows the protocol is public.\n')
        self.log_fetch('browse', 'https://example.test/source')
        task = _spike_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_spike_premise_rejection_without_any_fetch_refused(self):
        rel = self.write_artifact(
            'spikes/eval.md',
            '# Evaluation\nVerdict: impossible to evaluate. The premise '
            'is rejected; the data is not public.\n')
        task = _spike_task(libraryPath=rel)
        self.assertFalse(sim._completion_has_evidence({}, task))
        gap = sim._completion_evidence_gap(task)
        self.assertIn('no fetch evidence', gap)

    def test_spike_premise_rejection_with_unfetched_citation_refused(self):
        rel = self.write_artifact(
            'spikes/eval.md',
            '# Evaluation\nVerdict: impossible to evaluate (' 
            'https://not-fetched.example.test would be the source).\n')
        self.log_fetch('search_web', 'https://example.test/source')
        task = _spike_task(libraryPath=rel)
        self.assertFalse(sim._completion_has_evidence({}, task))
        gap = sim._completion_evidence_gap(task)
        self.assertIn('cites no source', gap)

    def test_spike_honest_refusal_still_passes(self):
        rel = self.write_artifact(
            'spikes/eval.md',
            '# Evaluation\nVerdict: blocked. model call failed: no provider '
            'available after circuit breaker. Will retry when the pool '
            'recovers.\n')
        task = _spike_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_spike_finding_report_with_fetched_citation_passes(self):
        rel = self.write_artifact(
            'spikes/finding.md',
            '# Finding\nConclusion: the connector supports batch export '
            '(https://example.test/source, fetched in-task).\n')
        self.log_fetch('browse', 'https://example.test/source')
        task = _spike_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_report_lane_uses_report_path_and_gate(self):
        rel = self.write_artifact(
            'reports/memo.md',
            '# Memo\nVerdict: the evaluation is infeasible without data.\n')
        task = _spike_task(taskType='report', reportPath=rel)
        self.assertFalse(sim._completion_has_evidence({}, task))


class TestHybridProvenance(ProvenanceGateBase):
    """Hybrid reports: web fetches grounded in in-task Library reads
    (live 2026-12-11, task-39747: louis's operator-verdict report named the
    exact Library files it read, but the gate only credited Library reads
    when NO web fetch had happened, so the card looped in completion-gate
    retries without ever converging)."""

    def log_read(self, path):
        conn = sqlite3.connect(serve.DB_PATH)
        conn.execute(
            'INSERT INTO action_log (ts, agent_id, action, details) VALUES (?,?,?,?)',
            (int(time.time()), 'tester', 'read_library_file',
             '{"path": "%s", "found": true}' % path))
        conn.commit()
        conn.close()

    def log_search(self, paths):
        """A search_library row as the tool now logs it: the matched paths
        ride the details (2026-12-16) so the gate can credit a cited path
        that matched an in-task search."""
        import json as _json
        conn = sqlite3.connect(serve.DB_PATH)
        conn.execute(
            'INSERT INTO action_log (ts, agent_id, action, details) VALUES (?,?,?,?)',
            (int(time.time()), 'tester', 'search_library',
             _json.dumps({'query': 'verdict', 'matches': len(paths),
                          'paths': list(paths)})))
        conn.commit()
        conn.close()

    def test_hybrid_report_citing_read_library_path_passes(self):
        """Fetches happened AND the report names a Library file actually
        read in-task: that citation is provenance, not a loophole."""
        rel = self.write_artifact(
            'reports/verdict.md',
            '# Verdict\nSources: library/archive/1797016470652-spike-task-'
            '39749.md and the fetched pages.\n')
        self.log_fetch('browse', 'https://example.test/source')
        self.log_read('archive/1797016470652-spike-task-39749.md')
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_citing_a_searched_library_path_passes(self):
        """A degraded run that only SEARCHED the Library (no read_library_file
        row) used to be refused 'no fetch evidence' even when its report
        cited exactly the paths its search returned (the ELI-5/6 digest-scan
        churn). The search row now carries the matched paths, and citing one
        of them is provenance: the snippet IS Library content."""
        rel = self.write_artifact(
            'reports/verdict.md',
            '# Verdict\nSources: library/archive/1797016470652-spike-task-'
            '39749.md and the fetched pages.\n')
        self.log_fetch('browse', 'https://example.test/source')
        self.log_search(['archive/1797016470652-spike-task-39749.md',
                         'findings/other.md'])
        task = _research_task(libraryPath=rel)
        self.assertTrue(sim._completion_has_evidence({}, task))

    def test_citing_a_library_path_nobody_read_still_refuses(self):
        """Naming a Library file without an observed read in-task is not
        provenance: the citation must match an observed read."""
        rel = self.write_artifact(
            'reports/verdict.md',
            '# Verdict\nSources: library/archive/1797016470652-spike-task-'
            '39749.md and the fetched pages.\n')
        self.log_fetch('browse', 'https://example.test/source')
        task = _research_task(libraryPath=rel)
        self.assertFalse(sim._completion_has_evidence({}, task))
        gap = sim._completion_evidence_gap(task)
        self.assertIn('cites no source', gap)

    def test_refusal_names_the_uncited_urls(self):
        """The refusal lists the fetched-but-uncited URLs so the fix is a
        one-step citation (the bare message sent task-39747 into a re-read
        spiral)."""
        rel = self.write_artifact('reports/verdict.md', '# Verdict\nNo sources.\n')
        self.log_fetch('browse', 'https://example.test/source-one')
        self.log_fetch('browse', 'https://example.test/source-two')
        task = _research_task(libraryPath=rel)
        gap = sim._completion_evidence_gap(task)
        self.assertIn('example.test/source-one', gap)
        self.assertIn('example.test/source-two', gap)


if __name__ == '__main__':
    unittest.main()
