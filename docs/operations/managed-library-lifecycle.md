# Shared orchestrator library activation

This rollout depends on platform-tools PR #572 and its normal main release.
The released runtime/API images are promoted in PR #1016. The isolated
administrative migration Job is merged in PR #1017; the read-only startup gate
requires its exact migration-170 ledger entry before activation can start. Do not substitute a
branch image or run the migration through ordinary runtime credentials.

The rollout enables `MANAGED_LIBRARY_OBSERVATION_ENABLED` on the existing
`mt5-native-bridge-main-runtime/orchestrator-shadow` container. Its read-only
schema init gate verifies the exact migration checksum and scoped RPC access,
and imports the new observer capability so an old image cannot pass silently.
The image attestation digest is derived from the container's actual pinned
image reference on every render.

No new per-strategy Deployment or static research manifest is introduced.
The five already-online, unbound core/SR instances are discovered through the
registry. Existing externally bound runs retain their current owners. The
runtime atomically creates a fresh immutable research run and resumes it on
restart. Observation does not enable publication or execution.

After reconciliation, run this read-only acceptance query against the primary:

```sql
SELECT v.evaluator_key, i.online, i.execution_mode, i.execution_eligible,
       i.attributes->>'orchestrator_run_id' AS run_id,
       b.status, b.revision, b.heartbeat_at, b.last_evaluation_at,
       h.status AS health, h.streams_json
FROM strategy_mgmt.strategy_instance_v2 i
JOIN strategy_mgmt.strategy_version v ON v.id=i.strategy_version_id
LEFT JOIN research.managed_library_observation b ON b.instance_id=i.id
LEFT JOIN research.strategy_library_forward_health h ON h.run_id=b.run_id
WHERE v.evaluator_key IN (
  'library.core@V3', 'library.sr_retest_fvg@V2',
  'library.sr_retest_structural@V2', 'library.sr_retest_trend@V2',
  'library.sr_retest_volatility@V2'
)
ORDER BY v.evaluator_key;
```

For each online unbound acceptance instance, verify one managed run, a current
heartbeat, execution mode OFF, and eligibility false. Existing publication
flags must be unchanged. During open-market activity, evaluation timestamps
must advance with new completed bars. Bootstrap, heartbeat-only cycles,
duplicate retries, and closed-market stale data must not fabricate evaluation
progress. Blocked streams must expose their actual cache/data reason.

Confirm existing external research runs retain their prior run IDs and keep
progressing. The observation API should show managed ownership, stream health,
and lifecycle status for the newly bound instances.

For rollback, first turn the managed instances offline through the observation
control, then revert the runtime switch/image. Preserve all ownership and
research history. Do not point external event consumers at managed POLL runs.
