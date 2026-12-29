"""Inventory rendered observer images without logging environment values."""
import sys
import yaml


def inventory(resources):
    deployments = {r['metadata']['name']: r['spec'] for r in resources
                   if r and r.get('kind') in ('Deployment', 'StatefulSet', 'DaemonSet')}
    collector = next(c['image'] for c in deployments['market-data-collector']
                     ['template']['spec']['containers'] if c['name'] == 'collector')
    for name, spec in sorted(deployments.items()):
        for container in spec['template']['spec']['containers']:
            image = container['image']
            if not any(word in (name + ' ' + container['name']).lower()
                       for word in ('observer', 'orchestrator', 'canary', 'pa-tick', 'forward')):
                continue
            status = ('same-image' if image == collector else
                      'reader-layer' if '/trading-platform-reader-compat@' in image else
                      'different-image')
            pin = image.partition('@sha256:')[2][:12] or 'unpinned'
            yield name, container['name'], spec.get('replicas', 1), pin, status


if __name__ == '__main__':
    rows = list(inventory(yaml.safe_load_all(sys.stdin)))
    if not rows:
        raise SystemExit('No observer workloads found')
    print('| Workload | Container | Desired replicas | Digest | Collector comparison |')
    print('|---|---|---:|---|---|')
    for row in rows:
        print('| ' + ' | '.join(map(str, row)) + ' |')
