"""Validate rendered storage cutover wiring; this does not certify image contents."""
import argparse
from copy import deepcopy
import json
import re
from pathlib import Path
import yaml

MAIN='mt5-native-bridge-main-runtime'
COMPONENT_WORKLOADS={
    'market-data-collector',
    'mt5-native-bridge-main-runtime',
    'liquidity-live-runtime',
}
COMPONENT_RELEASES={
    515: {
        'repository': 'strat-relay/platform-tools',
        'workflow': 'Release',
        'run_number': 515,
        'run_id': 49758096275,
        'commit': 'ae81643e43ed35556e1fddc65b80190bf2bb52a5',
        'runtime_reference': 'ghcr.io/strat-relay/trading-platform-runtime@sha256:cee610910d29da4604fca78adb34ad05b9f407ed241886d41311e5dcb49d272a',
    },
    517: {
        'repository': 'strat-relay/platform-tools',
        'workflow': 'Release',
        'run_number': 517,
        'run_id': 49970391694,
        'commit': '6e98bcab2f0ee5c24eb4a99866c6c8b708b48210',
        'runtime_reference': 'ghcr.io/strat-relay/trading-platform-runtime@sha256:e5f4b1ee9004a9900549309dd7c57fc5abfecc11304f94377285ede02e17c1cb',
    },
}


PROMOTION_RELEASE = {
    'repository': 'strat-relay/platform-tools',
    'workflow': 'Release',
    'run_number': 518,
    'run_id': 50123119660,
    'commit': '71b48c79364f94c119c2fa4448d4271c183514b5',
    'runtime_reference': 'ghcr.io/strat-relay/trading-platform-runtime@sha256:19d58a4a0dc9e390329f40d1b27cd64624d4fd4a1d21a401ac9f7ea7772cfa57',
    'control_api_reference': 'ghcr.io/strat-relay/trading-platform-control-api@sha256:c6e50a09bb96ff6adebbe5cb59bd9e8faf3638977b97fa3c56bd4df7fff7ff41'
}
PROMOTION_WORKLOADS = {MAIN, 'platform-signals-api'}
PROMOTION_MIGRATION_161 = 'ed7dbddf56f73f2ebbf247e82d35416f070b734748814f693dd89b1960c8094b'


def _resources(documents):
    resources={(d['kind'],d['metadata']['name']):d for d in documents if d}
    return resources


def _validate_common(documents, expected_image):
    resources=_resources(documents)
    main=resources[('Deployment',MAIN)]
    assert main['spec']['strategy']['type']=='Recreate','old source containers must stop before import'
    spec=main['spec']['template']['spec']
    containers={c['name']:c for c in spec['containers']}
    image=containers['context-paper']['image']
    assert re.fullmatch(r'ghcr.io/strat-relay/trading-platform-runtime@sha256:[a-f0-9]{64}',image),'immutable main runtime digest required'
    if expected_image is not None:
        assert image==expected_image,'runtime must match the selected immutable release artifact'
    assert set(containers)=={'context-paper','context-v2-research','orchestrator-shadow','context-post-exit-observer'}
    assert all(container['image']==image for container in containers.values()),\
        'all Context runtime containers must use the selected immutable release artifact'
    init=spec['initContainers']
    assert len(init)==2,'Context runtime must have exactly the two validated init containers'
    assert [c['name'] for c in init[:2]]==['context-v1-schema','context-v1-import'],'schema must precede import'
    for container in init[:2]:
        assert container['image']==image,'init containers must inherit the promoted runtime digest'
        assert container['securityContext']['readOnlyRootFilesystem'] is True
        assert container['securityContext']['allowPrivilegeEscalation'] is False
    schema=' '.join(init[0]['args'])
    assert 'context_structure_retrace.runtime_store import RuntimeStore' in schema,'new runtime capability gate missing'
    assert "version='098'" in schema,'migration 098 gate missing'
    assert init[1]['command']==['python','-m','context_structure_retrace.bootstrap_runtime']
    assert init[1]['args']==['--offline']
    assert any(v['name']=='runtime' and v['mountPath']=='/work' and v.get('readOnly') is True
               for v in init[1]['volumeMounts']),'source PVC must be read-only during import'
    for name in ('context-paper','orchestrator-shadow','context-post-exit-observer'):
        env={item['name']:item for item in containers[name]['env']}
        assert env['CONTEXT_V1_STORAGE_MODE']['value']=='POSTGRES',name+' storage mode mismatch'
        assert env['CONTEXT_V1_RUNTIME_STREAM']['value']=='context-v1:phase6',name+' stream mismatch'
        assert env['CONTEXT_V1_RUNTIME_INSTANCE']['value']=='phase6',name+' instance mismatch'
    env={e['name']:e for e in containers['orchestrator-shadow']['env']}
    assert env['SIGNAL_CONFIDENCE_CAPTURE']['value']=='true'
    if env.get('MANAGED_LIBRARY_OBSERVATION_ENABLED', {}).get('value') == 'true':
        assert 'from orchestration.managed_library import ManagedLibraryObserver' in schema, 'managed runtime capability gate missing'
        assert "('170', '51bfff98d547429b37612bccdcad0db1d923083056d569f1f96d6034dd2a1e1f')" in schema, 'managed observation migration gate missing'
        assert 'SET TRANSACTION READ ONLY' in schema and 'apply_migrations' not in schema, 'managed schema gate must be read-only'
        assert all(signature in schema for signature in (
            'research.begin_managed_library_observation(jsonb,bigint)',
            'research.commit_managed_library_observation(uuid,bigint,jsonb,jsonb,jsonb)',
        )), 'managed RPC permission gates missing'
        assert 'has_function_privilege' in schema, 'managed RPC access must be checked'
        assert env['RUNTIME_IMAGE_DIGEST']['value'] == containers['orchestrator-shadow']['image'].split('@', 1)[1], 'attestation must identify the actual runtime image'
    cron=resources[('CronJob','signal-confidence-reconcile')]['spec']
    assert cron['concurrencyPolicy']=='Forbid'
    assert cron['schedule']=='* * * * *'
    job=cron['jobTemplate']['spec']
    assert job['activeDeadlineSeconds']<=300
    pod=job['template']['spec']
    assert pod['automountServiceAccountToken'] is False
    worker=pod['containers'][0]
    assert worker['command']==['python','-m','platform_api.signal_quality.backfill_confidence']
    assert worker['args']==['--limit','100']
    for name in ('signal-confidence-reconcile-egress','signal-confidence-reconcile-postgres-ingress'):
        assert ('NetworkPolicy',name) in resources,'missing confidence database network path'
    return resources,image


def validate(documents,release=None):
    expected_image=None
    if release:
        refs={entry['name']:entry['reference'] for entry in release['images']}
        expected_image=refs['trading-platform-runtime']
    resources,image=_validate_common(documents,expected_image)
    worker=resources[('CronJob','signal-confidence-reconcile')]['spec']['jobTemplate']['spec']['template']['spec']['containers'][0]
    assert worker['image']==image,'confidence reconciliation must use the promoted runtime digest'
    return {'configuration_valid':True,'runtime_image':image,
            'backend_release_prerequisite':'platform-tools PR #344 main release and image promotion must be verified before merge'}


def _validate_promotion_component(documents, scope, base_documents):
    """Release 518: only Console promotion runtime/API wiring, no other rollout."""
    assert scope.get('release') == PROMOTION_RELEASE, 'unapproved promotion release provenance'
    assert set(scope.get('workloads', ())) == PROMOTION_WORKLOADS, 'promotion workload scope mismatch'
    resources, image = _validate_common(documents, PROMOTION_RELEASE['runtime_reference'])
    base = _resources(base_documents)
    assert set(resources) == set(base), 'promotion and base renders have different resource sets'
    changed = {key for key in resources if resources[key] != base[key]}
    assert changed == {('Deployment', name) for name in PROMOTION_WORKLOADS}, 'unexpected promotion resource changes'

    # Normalize only the approved fields. Everything else, including migration
    # Jobs and unrelated workloads, must match the base render exactly.
    def normalize_added_env(container, old, required):
        names = set(required)
        assert not names.intersection(e['name'] for e in old['env']), 'promotion env already exists in base'
        for name, value in required.items():
            expected = {'name': name, 'value' if isinstance(value, str) else 'valueFrom': value}
            assert [e for e in container['env'] if e['name'] == name] == [expected], f'bad promotion binding: {name}'
        container['env'] = [e for e in container['env'] if e['name'] not in names]

    key = ('Deployment', MAIN)
    actual = deepcopy(resources[key])
    original = base[key]
    pod = actual['spec']['template']['spec']
    old_pod = original['spec']['template']['spec']
    for field in ('containers', 'initContainers'):
        old_by_name = {c['name']: c for c in old_pod[field]}
        assert set(old_by_name) == {c['name'] for c in pod[field]}
        for c in pod[field]:
            old = old_by_name[c['name']]
            assert c['image'] == image
            c['image'] = old['image']
            if c['name'] == 'orchestrator-shadow':
                expected = {
                    'RUNTIME_INSTANCE_ID': {'fieldRef': {'fieldPath': 'metadata.name'}},
                    'RUNTIME_WORKLOAD_IDENTITY': 'trading/mt5-native-bridge-main-runtime/orchestrator-shadow',
                    'RUNTIME_IMAGE_DIGEST': image.split('@', 1)[1],
                    'RUNTIME_CONFIG_REVISION': {'secretKeyRef': {'name': 'trading-csr-runtime-authorization', 'key': 'config_revision', 'optional': True}},
                    'CSR_RUNTIME_ASSIGNMENTS': {'secretKeyRef': {'name': 'trading-csr-runtime-authorization', 'key': 'assignments', 'optional': True}},
                }
                for name, value in expected.items():
                    assert [e for e in c['env'] if e['name'] == name] == [
                        {'name': name, 'value' if isinstance(value, str) else 'valueFrom': value}
                    ], f'bad CSR binding: {name}'
                normalize_added_env(c, old, {'CSR_RUNTIME_DISCOVER_ASSIGNMENTS': 'true'})
                next(e for e in c['env'] if e['name'] == 'RUNTIME_IMAGE_DIGEST')['value'] = next(
                    e for e in old['env'] if e['name'] == 'RUNTIME_IMAGE_DIGEST')['value']
            if c['name'] == 'context-v1-schema':
                assert len(old['args']) == len(c['args']) == 1
                previous = old['args'][0]
                line160 = "('160', '42aca0aff0e23098289b43b1b4ffd364faa4ccaf77e1a5984d44e24582b69e6f'),"
                line161 = f"('161', '{PROMOTION_MIGRATION_161}'),"
                assert line160 in previous and "['098', '158', '159', '160']" in previous
                expected_script = previous.replace(line160, line160 + '\n            ' + line161).replace(
                    "['098', '158', '159', '160']", "['098', '158', '159', '160', '161']")
                assert c['args'] == [expected_script], 'exact read-only migration 161 gate required'
                assert 'SET TRANSACTION READ ONLY' in expected_script and 'apply_migrations' not in expected_script
                c['args'] = old['args']
    assert actual == original, 'unapproved Context promotion configuration change'

    key = ('Deployment', 'platform-signals-api')
    actual = deepcopy(resources[key])
    original = base[key]
    pod = actual['spec']['template']['spec']
    old_pod = original['spec']['template']['spec']
    assert [c['name'] for c in pod['containers']] == ['api']
    c, old = pod['containers'][0], old_pod['containers'][0]
    assert c['image'] == PROMOTION_RELEASE['control_api_reference'], 'control API must use the approved release image'
    c['image'] = old['image']
    normalize_added_env(c, old, {
        'TRADING_CSR_APPROVER_DSN': {'secretKeyRef': {'name': 'trading-csr-approver-db', 'key': 'dsn', 'optional': True}},
        'TRADING_CSR_CONTROL_PLANE_DSN': {'secretKeyRef': {'name': 'trading-csr-control-plane-db', 'key': 'dsn', 'optional': True}},
        'CSR_PROMOTION_WORKLOAD_IDENTITY': 'trading/mt5-native-bridge-main-runtime/orchestrator-shadow',
        'CSR_PROMOTION_REQUIRE_DISTINCT_OPERATOR': 'false',
    })
    assert actual == original, 'unapproved control API promotion configuration change'
    collector = resources[('Deployment', 'market-data-collector')]
    collector_env = {e['name']: e.get('value') for e in collector['spec']['template']['spec']['containers'][0]['env']}
    assert collector_env.get('MARKET_DATA_EVENT_MODE') == 'JETSTREAM_OUTBOX'
    return {'configuration_valid': True, 'validation_mode': 'component',
            'runtime_image': image, 'control_api_image': PROMOTION_RELEASE['control_api_reference'],
            'release_run': 518, 'unchanged_workload': 'signal-confidence-reconcile'}


def validate_component(documents,scope,base_documents):
    assert scope.get('mode')=='component','component validation requires an explicit component scope'
    release=scope.get('release') or {}
    release_number=release.get('run_number')
    if release_number == 518:
        return _validate_promotion_component(documents, scope, base_documents)
    assert release_number in COMPONENT_RELEASES,'unsupported component release'
    expected_release=COMPONENT_RELEASES[release_number]
    assert release==expected_release,'component release provenance is not the approved immutable artifact'
    assert set(scope.get('workloads',()))==COMPONENT_WORKLOADS,'component workload scope mismatch'
    resources,image=_validate_common(documents,expected_release['runtime_reference'])
    base=_resources(base_documents)
    assert set(resources)==set(base),'component and base renders have different resource sets'
    changed={key for key in resources if resources[key]!=base[key]}
    expected={('Deployment',name) for name in COMPONENT_WORKLOADS}
    assert changed==expected,f'unexpected rendered resource changes: {sorted(changed-expected)}'
    assert resources[('CronJob','signal-confidence-reconcile')]==base[('CronJob','signal-confidence-reconcile')],\
        'signal-confidence-reconcile must remain unchanged in component mode'
    # Normalize only the explicitly approved fields, then compare whole resources.
    for name in COMPONENT_WORKLOADS:
        key=('Deployment',name)
        actual=deepcopy(resources[key])
        original=base[key]
        pod=actual['spec']['template']['spec']
        old_pod=original['spec']['template']['spec']
        for field in ('containers','initContainers'):
            old_by_name={c['name']:c for c in old_pod.get(field, [])}
            assert set(old_by_name)=={c['name'] for c in pod.get(field, [])}
            for c in pod.get(field, []):
                old=old_by_name[c['name']]
                assert c['image']==image, f"{name}/{c['name']} must use the component digest"
                c['image']=old['image']
                if name=='market-data-collector' and c['name']=='collector':
                    current=next(e for e in c['env'] if e['name']=='MARKET_DATA_EVENT_MODE')
                    assert current=={'name':'MARKET_DATA_EVENT_MODE','value':'JETSTREAM_OUTBOX'}
                    current.update(next(e for e in old['env'] if e['name']=='MARKET_DATA_EVENT_MODE'))
                if name==MAIN and c['name']=='orchestrator-shadow':
                    expected_env={
                        'RUNTIME_INSTANCE_ID': {'fieldRef': {'fieldPath':'metadata.name'}},
                        'RUNTIME_WORKLOAD_IDENTITY': 'trading/mt5-native-bridge-main-runtime/orchestrator-shadow',
                        'RUNTIME_IMAGE_DIGEST': image.split('@',1)[1],
                        'RUNTIME_CONFIG_REVISION': {'secretKeyRef': {'name':'trading-csr-runtime-authorization','key':'config_revision','optional':True}},
                        'CSR_RUNTIME_ASSIGNMENTS': {'secretKeyRef': {'name':'trading-csr-runtime-authorization','key':'assignments','optional':True}},
                    }
                    for env_name, value in expected_env.items():
                        matches=[e for e in c['env'] if e['name']==env_name]
                        assert matches==[{'name':env_name, 'value' if isinstance(value,str) else 'valueFrom':value}], f'bad CSR binding: {env_name}'
                    if release_number==515:
                        c['env']=[e for e in c['env'] if e['name'] not in expected_env]
                    else:
                        # Subsequent rollout preserves all existing enrollment
                        # references and changes only the declared image digest.
                        previous=next(e for e in old['env'] if e['name']=='RUNTIME_IMAGE_DIGEST')
                        next(e for e in c['env'] if e['name']=='RUNTIME_IMAGE_DIGEST')['value']=previous['value']
                if name==MAIN and c['name']=='context-v1-schema':
                    script=' '.join(c['args'])
                    assert 'SET TRANSACTION READ ONLY' in script and 'apply_migrations' not in script
                    assert all(checksum in script for checksum in (
                        '5c60f431af35ab36f8789743457e6b7c9dce9c112a2190247d0bdc63fc34792f',
                        'c6bf61954b62b95063e637a76db81e559fae16406789cccf98cd27b520e87fb5',
                    )), 'administrative migration ledger checks are required'
                    assert c['env']==[{'name':'TRADING_POSTGRES_DSN','valueFrom':{'secretKeyRef':{'name':'trading-runtime-endpoints','key':'TRADING_POSTGRES_DSN'}}}], 'schema check must use ordinary runtime credentials'
                    if release_number==517:
                        # Only add the verified 160 ledger gate to the existing
                        # read-only script; do not allow arbitrary startup SQL.
                        assert len(old['args'])==1 and len(c['args'])==1
                        previous=old['args'][0]
                        line159="('159', 'c6bf61954b62b95063e637a76db81e559fae16406789cccf98cd27b520e87fb5'),"
                        line160="('160', '42aca0aff0e23098289b43b1b4ffd364faa4ccaf77e1a5984d44e24582b69e6f'),"
                        assert line159 in previous and "['098', '158', '159']" in previous
                        expected_script=previous.replace(line159,line159+'\n            '+line160).replace(
                            "['098', '158', '159']", "['098', '158', '159', '160']")
                        assert c['args']==[expected_script], 'exact read-only migration 160 gate required'
                    c['args']=old['args']
                    c['env']=old['env']
        assert actual==original, f'unapproved configuration change in {name}'
    collector=resources[('Deployment','market-data-collector')]
    collector_env={e['name']:e.get('value') for e in collector['spec']['template']['spec']['containers'][0]['env']}
    assert collector_env.get('MARKET_DATA_EVENT_MODE')=='JETSTREAM_OUTBOX',\
        'component rollout must preserve the intentional collector event overlay'
    return {'configuration_valid':True,'validation_mode':'component',
            'runtime_image':image,'release_run':release_number,
            'unchanged_workload':'signal-confidence-reconcile'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rendered',type=Path)
    parser.add_argument('--release',type=Path)
    parser.add_argument('--mode',choices=('coordinated','component'),default='coordinated')
    parser.add_argument('--component-scope',type=Path)
    parser.add_argument('--base-rendered',type=Path)
    args=parser.parse_args()
    documents=list(yaml.safe_load_all(args.rendered.read_text()))
    if args.mode=='component':
        if not args.component_scope or not args.base_rendered:
            parser.error('component mode requires --component-scope and --base-rendered')
        scope=json.loads(args.component_scope.read_text())
        base_documents=list(yaml.safe_load_all(args.base_rendered.read_text()))
        result=validate_component(documents,scope,base_documents)
    else:
        release=json.loads(args.release.read_text()) if args.release else None
        result=validate(documents,release)
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
