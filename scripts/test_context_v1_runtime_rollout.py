from copy import deepcopy
import json
import os
from pathlib import Path
import unittest
import yaml

try:
    from check_context_v1_runtime_rollout import validate, validate_component, MAIN
except ModuleNotFoundError:
    from scripts.check_context_v1_runtime_rollout import validate, validate_component, MAIN


@unittest.skipUnless(os.getenv('CONTEXT_V1_RENDERED_MANIFEST'),'rendered manifest not configured')
class ContextRuntimeRolloutTests(unittest.TestCase):
    def setUp(self):
        self.mode=os.getenv('CONTEXT_V1_VALIDATION_MODE','coordinated')
        self.documents=list(yaml.safe_load_all(Path(os.environ['CONTEXT_V1_RENDERED_MANIFEST']).read_text()))
        if self.mode=='component':
            self.base_documents=list(yaml.safe_load_all(Path(os.environ['CONTEXT_V1_BASE_RENDERED_MANIFEST']).read_text()))
            self.scope=json.loads(Path(os.environ['CONTEXT_V1_COMPONENT_SCOPE']).read_text())
        else:
            self.release=json.loads(Path(os.environ['CONTEXT_V1_RELEASE_MANIFEST']).read_text())
        self.main=next(d for d in self.documents if d and d['kind']=='Deployment' and d['metadata']['name']==MAIN)
        self.spec=self.main['spec']['template']['spec']
        self.cron=next(d for d in self.documents if d and d['kind']=='CronJob' and d['metadata']['name']=='signal-confidence-reconcile')

    def rejected(self):
        with self.assertRaises((AssertionError,KeyError)):
            if self.mode=='component':
                validate_component(self.documents,self.scope,self.base_documents)
            else:
                validate(self.documents,self.release)

    def test_selected_render_is_valid(self):
        if self.mode=='component':
            result=validate_component(self.documents,self.scope,self.base_documents)
        else:
            result=validate(self.documents,self.release)
        self.assertTrue(result['configuration_valid'])

    def test_coordinated_validator_remains_strict(self):
        if self.mode!='component':
            self.assertTrue(validate(self.documents,self.release)['configuration_valid'])
            return
        documents=deepcopy(self.documents)
        main=next(d for d in documents if d and d['kind']=='Deployment' and d['metadata']['name']==MAIN)
        image=next(c for c in main['spec']['template']['spec']['containers'] if c['name']=='context-paper')['image']
        cron=next(d for d in documents if d and d['kind']=='CronJob' and d['metadata']['name']=='signal-confidence-reconcile')
        cron['spec']['jobTemplate']['spec']['template']['spec']['containers'][0]['image']=image
        release={'images':[{'name':'trading-platform-runtime','reference':image}]}
        self.assertTrue(validate(documents,release)['configuration_valid'])

    def test_concurrent_old_source_is_rejected(self):
        self.main['spec']['strategy']['type']='RollingUpdate';self.rejected()

    def test_writable_import_source_is_rejected(self):
        self.spec['initContainers'][1]['volumeMounts'][0]['readOnly']=False;self.rejected()

    def test_import_before_schema_is_rejected(self):
        self.spec['initContainers'].reverse();self.rejected()

    def test_mismatched_component_storage_mode_is_rejected(self):
        for c in self.spec['containers']:
            if c['name']=='context-post-exit-observer':
                next(e for e in c['env'] if e['name']=='CONTEXT_V1_STORAGE_MODE')['value']='FILE'
        self.rejected()

    def test_unpublished_tag_instead_of_digest_is_rejected(self):
        next(c for c in self.spec['containers'] if c['name']=='context-paper')['image']='ghcr.io/strat-relay/trading-platform-runtime:latest'
        self.rejected()

    def test_mismatched_reconcile_image_is_rejected(self):
        self.cron['spec']['jobTemplate']['spec']['template']['spec']['containers'][0]['image']='other-image'
        self.rejected()

    def test_unbounded_reconcile_batch_is_rejected(self):
        self.cron['spec']['jobTemplate']['spec']['template']['spec']['containers'][0]['args']=['--limit','1000']
        self.rejected()

    def test_overlapping_reconciliation_is_rejected(self):
        self.cron['spec']['concurrencyPolicy']='Allow';self.rejected()

    def test_missing_database_network_path_is_rejected(self):
        self.documents=[d for d in self.documents if not (d and d['metadata']['name']=='signal-confidence-reconcile-postgres-ingress')]
        self.rejected()

    def test_collector_digest_is_required(self):
        if self.mode!='component':
            self.skipTest('component rollout only')
        collector=next(d for d in self.documents if d and d['metadata']['name']=='market-data-collector' and d['kind']=='Deployment')
        collector['spec']['template']['spec']['containers'][0]['image']='other-image'
        self.rejected()

    def test_unapproved_liquidity_configuration_is_rejected(self):
        if self.mode!='component':
            self.skipTest('component rollout only')
        liquidity=next(d for d in self.documents if d and d['metadata']['name']=='liquidity-live-runtime' and d['kind']=='Deployment')
        env=liquidity['spec']['template']['spec']['containers'][0]['env']
        next(e for e in env if e['name']=='LIQUIDITY_LIVE_RUNTIME_MODE')['value']='LIVE'
        self.rejected()

    def test_migration_application_in_init_is_rejected(self):
        if self.mode!='component':
            self.skipTest('component rollout only')
        self.spec['initContainers'][0]['args'][0]+='\napply_migrations(conn)'
        self.rejected()

    def test_binding_requires_approved_workload_identity(self):
        if self.mode!='component':
            self.skipTest('component rollout only')
        env=next(c for c in self.spec['containers'] if c['name']=='orchestrator-shadow')['env']
        next(e for e in env if e['name']=='RUNTIME_WORKLOAD_IDENTITY')['value']='unapproved'
        self.rejected()

    def test_missing_migration_160_gate_is_rejected(self):
        if self.mode!='component' or self.scope['release']['run_number']!=517:
            self.skipTest('release 517 only')
        self.spec['initContainers'][0]['args'][0]=self.spec['initContainers'][0]['args'][0].replace(
            '42aca0aff0e23098289b43b1b4ffd364faa4ccaf77e1a5984d44e24582b69e6f', '0'*64)
        self.rejected()

    def test_enrollment_secret_change_is_rejected(self):
        if self.mode!='component':
            self.skipTest('component rollout only')
        env=next(c for c in self.spec['containers'] if c['name']=='orchestrator-shadow')['env']
        next(e for e in env if e['name']=='CSR_RUNTIME_ASSIGNMENTS')['valueFrom']['secretKeyRef']['name']='wrong-secret'
        self.rejected()

    def promotion_only(self):
        if self.mode != 'component' or self.scope['release']['run_number'] != 518:
            self.skipTest('release 518 only')

    def test_promotion_migration_161_gate_is_required(self):
        self.promotion_only()
        self.spec['initContainers'][0]['args'][0] = self.spec['initContainers'][0]['args'][0].replace(
            'ed7dbddf56f73f2ebbf247e82d35416f070b734748814f693dd89b1960c8094b', '0'*64)
        self.rejected()

    def test_promotion_discovery_is_required(self):
        self.promotion_only()
        env = next(c for c in self.spec['containers'] if c['name']=='orchestrator-shadow')['env']
        next(e for e in env if e['name']=='CSR_RUNTIME_DISCOVER_ASSIGNMENTS')['value'] = 'false'
        self.rejected()

    def test_promotion_control_api_digest_is_required(self):
        self.promotion_only()
        api = next(d for d in self.documents if d and d['kind']=='Deployment' and d['metadata']['name']=='platform-signals-api')
        api['spec']['template']['spec']['containers'][0]['image'] = 'wrong-image'
        self.rejected()

    def test_promotion_dedicated_dsn_is_required(self):
        self.promotion_only()
        api = next(d for d in self.documents if d and d['kind']=='Deployment' and d['metadata']['name']=='platform-signals-api')
        env = api['spec']['template']['spec']['containers'][0]['env']
        next(e for e in env if e['name']=='TRADING_CSR_CONTROL_PLANE_DSN')['valueFrom']['secretKeyRef']['name']='trading-runtime-endpoints'
        self.rejected()

    def test_promotion_no_privileged_dsn_in_runtime(self):
        self.promotion_only()
        env = next(c for c in self.spec['containers'] if c['name']=='orchestrator-shadow')['env']
        env.append({'name': 'TRADING_CSR_CONTROL_PLANE_DSN', 'valueFrom': {'secretKeyRef': {'name': 'trading-csr-control-plane-db', 'key': 'dsn'}}})
        self.rejected()

    def test_promotion_migration_job_unchanged(self):
        self.promotion_only()
        job = next(d for d in self.documents if d and d['kind']=='Job')
        job['spec']['template']['spec']['containers'][0]['image'] = 'wrong-image'
        self.rejected()

    def managed_only(self):
        env=next(c for c in self.spec['containers'] if c['name']=='orchestrator-shadow')['env']
        if not any(e['name']=='MANAGED_LIBRARY_OBSERVATION_ENABLED' and e.get('value')=='true' for e in env):
            self.skipTest('managed library rollout only')

    def test_managed_library_requires_exact_migration(self):
        self.managed_only()
        self.spec['initContainers'][0]['args'][0]=self.spec['initContainers'][0]['args'][0].replace(
            '51bfff98d547429b37612bccdcad0db1d923083056d569f1f96d6034dd2a1e1f','0'*64)
        self.rejected()

    def test_managed_library_requires_new_image_capability(self):
        self.managed_only()
        self.spec['initContainers'][0]['args'][0]=self.spec['initContainers'][0]['args'][0].replace(
            'from orchestration.managed_library import ManagedLibraryObserver','')
        self.rejected()

    def test_managed_library_rejects_stale_attestation_image(self):
        self.managed_only()
        env=next(c for c in self.spec['containers'] if c['name']=='orchestrator-shadow')['env']
        next(e for e in env if e['name']=='RUNTIME_IMAGE_DIGEST')['value']='sha256:'+'0'*64
        self.rejected()

    def test_mismatched_release_provenance_is_rejected(self):
        if self.mode=='component':
            scope=deepcopy(self.scope)
            scope['release']['runtime_reference']='another-digest'
            with self.assertRaises(AssertionError):
                validate_component(self.documents,scope,self.base_documents)
        else:
            with self.assertRaises(AssertionError):
                validate(self.documents,{'images':[{'name':'trading-platform-runtime','reference':'another-digest'}]})


if __name__=='__main__':unittest.main()
