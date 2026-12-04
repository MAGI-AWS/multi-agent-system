"""Faults and concurrency at the execution boundary, independent of paid providers."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from iac_agent.budget import Budget, Limits, reserve, run_model, timeout
from iac_agent.llm.contracts import AgentError
from iac_agent.repository import RunStore
from iac_agent.service import RunService
from iac_agent.workflow import Workflow

REQUEST = 'Tạo S3 private ở Singapore.'


class BudgetTests(unittest.TestCase):
    def test_failed_call_reservation_survives_restart_and_configuration_change(self):
        saved = []
        model = Mock()
        model.generate.side_effect = AgentError('MODEL_UNAVAILABLE', 'lost response', retryable=True)
        budget = Budget(Limits(1, 2, 60), persist=saved.append)
        with budget.activate(), self.assertRaises(AgentError):
            run_model(model, 'prompt', {})
        restored = Budget(Limits(100, 100, 600), saved[-1])
        with restored.activate(), self.assertRaises(AgentError) as error:
            run_model(model, 'prompt', {})
        self.assertEqual('BUDGET_EXHAUSTED', error.exception.code)
        self.assertEqual(1, model.generate.call_count)

    def test_concurrent_tools_cannot_overspend_the_shared_budget(self):
        budget = Budget(Limits(1, 3, 60))
        def call():
            try:
                with budget.activate(): reserve('tool')
                return True
            except AgentError: return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(3, sum(pool.map(lambda _: call(), range(20))))

    def test_failed_persistence_prevents_the_model_call(self):
        model = Mock()
        budget = Budget(persist=Mock(side_effect=OSError('database unavailable')))
        with budget.activate(), self.assertRaises(OSError):
            run_model(model, 'prompt', {})
        model.generate.assert_not_called()

    def test_expired_runtime_blocks_calls_and_clamps_transport_timeout(self):
        budget = Budget(Limits(1, 1, 60))
        with budget.activate():
            self.assertLessEqual(timeout(180), 60)
            budget.started -= 61
            with self.assertRaises(AgentError): run_model(Mock(), 'prompt', {})


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = RunStore(Path(self.temp.name) / 'engine.sqlite')

    def test_checkpoint_resumes_next_node_without_repeating_planner(self):
        checkpoints = []
        def crash(value):
            checkpoints.append(json.loads(json.dumps(value)))
            if value['stage'] == 'write_and_check': raise OSError('process stopped')
        with self.assertRaises(OSError):
            Workflow().run(REQUEST, [], lambda *_: None, checkpoint_callback=crash)
        recovered = Workflow()
        recovered._nodes['plan'] = Mock(side_effect=AssertionError('Planner was repeated'))
        result = recovered.run(REQUEST, [], lambda *_: None, checkpoint=checkpoints[-1])
        self.assertEqual('SUCCEEDED', result['status'])
        recovered._nodes['plan'].assert_not_called()
        changed = Workflow(validation='terraform')
        with self.assertRaises(AgentError) as error:
            changed.run(REQUEST, [], lambda *_: None, checkpoint=checkpoints[-1])
        self.assertEqual('CHECKPOINT_CONFIG_CHANGED', error.exception.code)

    def test_lease_fences_old_worker_after_another_worker_claims(self):
        created, _ = self.store.create(REQUEST, 'one')
        identifier = created['run_id']
        initial = Budget().snapshot()
        self.assertIsNotNone(self.store.claim_job(identifier, 1, 'a', 30, initial))
        self.assertIsNone(self.store.claim_job(identifier, 1, 'b', 30, initial))
        self.store.save_execution(identifier, 1, 'a', budget=Budget(Limits(1, 2, 60)).snapshot())
        with self.store._write() as db:
            db.execute('UPDATE run_execution SET lease_until=0')
        restored = self.store.claim_job(identifier, 1, 'b', 30, initial)
        self.assertEqual(1, restored['budget']['limits']['model_calls'])
        self.assertFalse(self.store.update(identifier, 1, {'status': 'SUCCEEDED'}, owner='a'))
        self.assertFalse(self.store.renew_job(identifier, 1, 'a', 30))
        with self.assertRaises(AgentError): self.store.save_execution(identifier, 1, 'a', checkpoint={})
        self.assertTrue(self.store.update(identifier, 1, {'status': 'DESIGN'}, owner='b'))

    def test_two_services_share_a_durable_job_without_duplicate_execution(self):
        calls = []
        class SlowWorkflow:
            def run(self, text, answers, update, *, frozen=None):
                calls.append(text)
                time.sleep(.1)
                return {'status': 'FAILED', 'error': {'code': 'TEST_FINISHED', 'message': 'fixture'}}
        created, _ = self.store.create(REQUEST, 'one')
        first = RunService(self.store, SlowWorkflow())
        second = RunService(RunStore(self.store.path), SlowWorkflow())
        try:
            deadline = time.monotonic() + 3
            while self.store.get(created['run_id'])['status'] != 'FAILED' and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual('FAILED', self.store.get(created['run_id'])['status'])
            self.assertEqual([REQUEST], calls)
        finally:
            first.close(); second.close()

    def test_abandoned_attempt_charges_uncertain_runtime_on_recovery(self):
        created, _ = self.store.create(REQUEST, 'abandoned')
        identifier = created['run_id']
        self.store.claim_job(identifier, 1, 'crashed', 30, Budget().snapshot())
        now = time.time()
        with self.store._write() as db:
            value = json.loads(db.execute('SELECT payload FROM run_execution').fetchone()[0])
            value['budget_saved_at'] = now - 10
            db.execute('UPDATE run_execution SET lease_until=?,payload=?', (now - 1, json.dumps(value)))
        recovered = self.store.claim_job(identifier, 1, 'new-worker', 30, Budget().snapshot())
        self.assertGreaterEqual(recovered['budget']['used']['seconds'], 9)

    def test_candidate_and_budget_survive_exhaustion_before_publish(self):
        workflow = Workflow()
        def review(state):
            reserve('tool'); reserve('tool')
            raise AssertionError('Budget should stop before this point')
        workflow._nodes['review'] = review
        with patch.dict('os.environ', {'IAC_RUN_MAX_TOOL_CALLS': '1'}):
            service = RunService(self.store, workflow)
        try:
            created = service.create({'text': REQUEST}, 'budget')
            deadline = time.monotonic() + 3
            while self.store.get(created['run_id'])['status'] not in {'FAILED', 'SUCCEEDED'} and time.monotonic() < deadline:
                time.sleep(.01)
            result = self.store.get(created['run_id'])
            self.assertEqual('BUDGET_EXHAUSTED', result['error']['code'])
            with self.store._connect() as db:
                execution = json.loads(db.execute('SELECT payload FROM run_execution').fetchone()[0])
            self.assertIn('aws_s3_bucket', execution['checkpoint']['candidate']['source'])
            self.assertEqual(1, execution['budget']['used']['tool_calls'])
            self.assertNotIn('files', result)
        finally: service.close()
