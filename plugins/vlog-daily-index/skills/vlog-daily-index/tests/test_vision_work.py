"""Whole-package/native lifecycle behavior, isolated synthetic state only."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_concurrency import fixture, invoke, native_capabilities, store, cli
from vlog_index import vision_work
from test_vision_route import claude_agent


def setup(root, specs):
    m, state, _ = fixture(root)
    m['sources'] = []
    for i, (sid, directory, start, count) in enumerate(specs):
        if not any(s['id'] == sid for s in m['sources']):
            m['sources'].append({'id': sid})
        pid = f'p{i:03}'; result = root / (pid + '.result.json')
        frames = [{'id': f'{pid}-f{j}', 'source_id': sid, 'time': start + j,
                   'path': str(root / 'synthetic-never-opened.jpg')} for j in range(count)]
        payload = {'package_id': pid, 'result_path': str(result),
            'source': {'id': sid, 'relative_path': directory + '/' + sid + '.mp4', 'duration': 99999},
            'frames': frames, 'core_frame_ids': [f['id'] for f in frames], 'transcripts': [], 'gps': []}
        package = root / (pid + '.package.json'); store.dump(package, payload)
        m['packages'].append({'id': pid, 'path': str(package), 'result_path': str(result),
                              'source_id': sid, 'status': 'waiting_ai', 'core_frame_ids': payload['core_frame_ids']})
    store.dump(state / 'manifest.json', m)
    return state, native_capabilities(root)


def next_work(state, caps=None, *args, free=8):
    options = ['vision-work', '--state', state, '--available-workers', free]
    if caps: options += ['--native-capabilities', caps]
    return invoke(*options, *args)


def bind(state, action, native='native-1'):
    return next_work(state, None, '--group-id', action['group_id'], '--native-agent-id', native)


def report(state, action, outcome='complete'):
    return next_work(state, None, '--group-id', action['group_id'], '--outcome', outcome,
                     '--reason', 'Synthetic native FINAL matches ' + action['group_id'])


def result(member, valid=True):
    p = store.read(member['package_path']); frames = p['frames']
    store.dump(member['result_path'], {'package_id': p['package_id'],
        'analysed_frame_ids': [f['id'] for f in frames] if valid else [],
        'observations': [{'source_id': p['source']['id'], 'start': f['time'], 'end': f['time'],
                         'description': 'Synthetic fixture observation', 'evidence_ids': [f['id']]} for f in frames],
        'events': [], 'interest_points': [], 'supplemental_requests': [], 'summary': 'Synthetic only'})


def finish(state, caps, action):
    for p in action['members']: result(p)
    report(state, action)
    assert next_work(state, caps)['next_action'] == 'import_results'
    imported = invoke('import-results', '--state', state)
    assert not imported['errors']


class VisualWork(unittest.TestCase):
    def test_drain_requires_accepted_shot_package_import(self):
        from types import SimpleNamespace
        from vlog_index import shot_work, shot_supplement
        for status in ('waiting_ai','invalid'):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as td:
                state,caps=setup(Path(td), [('s','a',0,2)])
                m=store.read(state/'manifest.json');p=m['packages'][0];p['status']=status;m['shot_records']={p['id']:{'accepted_path':'synthetic'}};store.dump(state/'manifest.json',m)
                args=SimpleNamespace(state=state,source_id=None,bundle_id=None,native_capabilities=None,available_workers=0,reserve_sol=1,native_agent_id=None,outcome=None,reason=None,drain=True)
                with patch.object(shot_work,'next_action',return_value={'next_action':'drain_complete'}), patch.object(shot_supplement,'import_successes',return_value=False):
                    action=cli.shot_work_action(args)
                self.assertEqual(action['next_action'],'root_correction');self.assertEqual(action['packages'][0]['package_id'],p['id'])

    def test_drain_waits_for_legacy_owner_before_invalid_correction(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,2)])
            m=store.read(state/'manifest.json'); p=m['packages'][0]; p['status']='invalid';store.dump(state/'manifest.json',m)
            root=state/'vision-dispatch';root.mkdir(exist_ok=True)
            store.dump(root/'claims.json',{p['id']:{'worker':'legacy-worker'}})
            action=next_work(state,caps,'--drain')
            self.assertEqual(action['next_action'],'wait');self.assertEqual(action['legacy_claims'],[p['id']])
            self.assertIn('confirm',action['note']);self.assertTrue((root/'claims.json').exists())
    def test_capacity_ignores_unverified_evidence_and_respects_configured_cap(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(10)])
            m=store.read(state/'manifest.json');m['config']['vision_concurrency']=6;store.dump(state/'manifest.json',m)
            snapshot=store.read(caps)
            for evidence in (' ',True,[],7):
                snapshot['host_capacity']={'evidence':evidence,'hard_total_workers':2,'desired_total_workers':12}
                store.dump(caps,snapshot);self.assertNotIn('advisories',next_work(state,caps,free=0))
            snapshot['host_capacity']={'evidence':'verified','hard_total_workers':8,'desired_total_workers':12}
            store.dump(caps,snapshot);self.assertNotIn('advisories',next_work(state,caps,free=0))

    def test_capacity_ignores_results_awaiting_import(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(4)])
            m=store.read(state/'manifest.json')
            for p in m['packages']: result({'package_path':p['path'],'result_path':p['result_path']})
            snapshot=store.read(caps);snapshot['host_capacity']={'evidence':'verified','hard_total_workers':3,'desired_total_workers':8};store.dump(caps,snapshot)
            action=next_work(state,caps);self.assertEqual(action['next_action'],'import_results');self.assertNotIn('advisories',action)

    def test_optional_capacity_file_cannot_break_import_or_wait(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); state,caps=setup(root, [('s','a',0,11)])
            action=next_work(state,caps); bind(state,action)
            result(action['members'][0]); broken=root/'missing.json'
            self.assertEqual(next_work(state,broken)['next_action'],'wait')
            report(state,action)
            self.assertEqual(next_work(state,broken)['next_action'],'import_results')
            broken.write_text('{bad')
            self.assertEqual(next_work(state,broken)['next_action'],'import_results')

        with tempfile.TemporaryDirectory() as td:
            root=Path(td);state,_=setup(root,[('s','a',0,11)]);missing=root/'missing.json'
            with self.assertRaises((OSError,ValueError)): next_work(state,missing)
            self.assertFalse((state/'vision-dispatch/claims.json').exists())
            manifest=store.read(state/'manifest.json'); manifest['packages'][0]['status']='success';store.dump(state/'manifest.json',manifest)
            self.assertEqual(next_work(state,missing)['next_action'],'visual_complete')

    def test_capacity_slot_units_and_malformed_source(self):
        for source in (None, [], 'bad'):
            self.assertEqual(vision_work.capacity_advisories({'source':source,'host_capacity':{'evidence':'synthetic'}},[1],1),[])
        snapshot={'source':{'kind':'current_session_native_tool','session_id':'synthetic'},
                  'host_capacity':{'evidence':'synthetic','hard_total_workers':1,'desired_total_workers':4}}
        self.assertEqual(len(vision_work.capacity_advisories(snapshot,[1]*3,1,3)),1)
        self.assertEqual(len(vision_work.capacity_advisories(snapshot,[1]*2,1,2)),1)
        snapshot['host_capacity']['hard_total_workers']=3
        self.assertEqual(len(vision_work.capacity_advisories(snapshot,[1]*2,1,2)),1)
        self.assertEqual(vision_work.capacity_advisories(snapshot,[1],1,1),[])
        snapshot['host_capacity']['hard_total_workers']=4
        self.assertEqual(vision_work.capacity_advisories(snapshot,[1]*2,1,2),[])
        snapshot['host_capacity']['desired_total_workers']=100
        self.assertEqual(len(vision_work.capacity_advisories(snapshot,[1]*3,1,3)),1)

    def test_visual_entry_capacity_total_slot_boundaries(self):
        for hard, count, evidence, expected in [(3,2,True,True),(4,2,True,False),(3,1,True,False),(3,2,False,False),(4,2,True,False)]:
            with self.subTest(hard=hard,count=count,evidence=evidence), tempfile.TemporaryDirectory() as td:
                state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(count)])
                value=store.read(caps)
                if evidence: value['host_capacity']={'evidence':'Synthetic report','hard_total_workers':hard,'desired_total_workers':4}
                store.dump(caps,value)
                action=next_work(state,caps,free=0)
                self.assertEqual(bool(action.get('advisories')),expected)
                self.assertEqual(action['next_action'],'wait')

    def test_capacity_advisories_use_evidence_and_deduplicate(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(4)])
            snapshot=store.read(caps)
            snapshot['host_capacity']={'evidence':'Synthetic host report', 'effective_context_tokens':120000,
                'required_context_tokens':180000, 'hard_total_workers':2, 'desired_total_workers':4}
            store.dump(caps,snapshot)
            first=next_work(state,caps)
            self.assertEqual(len(first['advisories']),2)
            self.assertNotIn('advisories',next_work(state,caps))
            snapshot.pop('host_capacity');store.dump(caps,snapshot)
            self.assertNotIn('advisories',next_work(state,caps,free=0))
    def test_capacity_advisory_rejects_unknown_and_small_queue(self):
        self.assertEqual(vision_work.capacity_advisories({},[1]*10,1),[])
        snapshot={'source':{'kind':'current_session_native_tool','session_id':'synthetic'},
                  'host_capacity':{'evidence':'synthetic','hard_total_workers':3,'desired_total_workers':4}}
        self.assertEqual(vision_work.capacity_advisories(snapshot,[1],1),[])
    def test_shot_action_saves_records_and_retries_after_lock_contention(self):
        from types import SimpleNamespace
        from vlog_index import shot_work, shot_supplement
        from vlog_index.store import RunLock
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,2)])
            args=SimpleNamespace(state=state,source_id=None,bundle_id=None,native_capabilities=None,available_workers=0,reserve_sol=1,native_agent_id=None,outcome=None,reason=None)
            def imported(m): m['shot_records']={'synthetic':{'value':1}}; return True
            with patch.object(shot_work,'next_action',return_value={'next_action':'complete'}), patch.object(shot_supplement,'import_successes',side_effect=imported), RunLock(state/'vision-dispatch'):
                self.assertEqual(cli.shot_work_action(args)['next_action'],'next')
            self.assertEqual(store.read(state/'manifest.json')['shot_records']['synthetic']['value'],1)

    def test_lock_io_failure_is_not_classified_as_contention(self):
        import errno, os
        if os.name=='nt': self.skipTest('POSIX flock error injection')
        from vlog_index.store import RunLock
        with tempfile.TemporaryDirectory() as td, patch('fcntl.flock',side_effect=OSError(errno.EIO,'synthetic I/O failure')):
            with self.assertRaises(OSError) as ctx:
                with RunLock(Path(td)): pass
            self.assertEqual(ctx.exception.errno,errno.EIO)

    def test_automatic_import_defers_when_dispatch_lock_busy(self):
        from types import SimpleNamespace
        from vlog_index.store import RunLock
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,2)])
            with RunLock(state/'vision-dispatch'):
                response=cli.import_results(SimpleNamespace(state=state,source_id=None,refresh=False),auto=True)
                self.assertEqual(response['deferred'],'vision_dispatch_lock_busy')
                with self.assertRaises(store.LockBusyError):
                    cli.import_results(SimpleNamespace(state=state,source_id=None,refresh=False))

    def test_automatic_import_defers_legacy_claim_but_manual_import_is_preserved(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,2)])
            m=store.read(state/'manifest.json'); member=m['packages'][0]
            root=state/'vision-dispatch'; root.mkdir(exist_ok=True)
            store.dump(root/'claims.json',{member['id']:{'worker':'legacy'}})
            result({'package_id':member['id'],'package_path':member['path'],'result_path':member['result_path']})
            args=SimpleNamespace(state=state,source_id=None,refresh=False)
            self.assertEqual(cli.import_results(args,auto=True)['imported'],[])
            self.assertEqual(cli.import_results(args)['imported'],[member['id']])

    def test_import_freezes_existing_candidates_before_ledger_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,2)])
            action=next_work(state,caps); bind(state,action)
            original=vision_work.recover
            def write_during_snapshot(root):
                result(action['members'][0])
                return original(root)
            with patch.object(vision_work,'recover',side_effect=write_during_snapshot):
                self.assertEqual(invoke('import-results','--state',state)['imported'],[])
            self.assertEqual(store.read(state/'manifest.json')['packages'][0]['status'],'waiting_ai')

    def test_finished_group_with_changed_original_is_not_imported(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,2)])
            action=next_work(state,caps); bind(state,action); result(action['members'][0]); report(state,action)
            path=Path(action['members'][0]['package_path']); original=store.read(path)
            changed=dict(original); changed['instructions']='changed'; store.dump(path,changed)
            self.assertEqual(invoke('import-results','--state',state)['imported'],[])
            self.assertEqual(store.read(state/'manifest.json')['packages'][0]['status'],'waiting_ai')
            self.assertEqual(next_work(state,caps)['next_action'],'root_package_recovery')
            store.dump(path,original)
            self.assertEqual(invoke('import-results','--state',state)['imported'],[action['members'][0]['package_id']])

    def test_import_recovers_transaction_before_checking_group(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,2)])
            action=next_work(state,caps); bind(state,action); result(action['members'][0])
            root=state/'vision-dispatch'
            store.dump(root/'transaction.json',{'claims':store.read(root/'claims.json'),'ledger':store.read(root/'groups.json')})
            (root/'groups.json').unlink()
            self.assertEqual(invoke('import-results','--state',state)['imported'],[])
            self.assertFalse((root/'transaction.json').exists())
            self.assertEqual(store.read(state/'manifest.json')['packages'][0]['status'],'waiting_ai')

    def test_running_draft_waits_for_native_final_before_import(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,2)])
            action=next_work(state,caps); bind(state,action)
            member=action['members'][0]; result(member,valid=False)
            self.assertNotEqual(next_work(state,caps)['next_action'],'import_results')
            self.assertEqual(invoke('import-results','--state',state)['imported'],[])
            self.assertEqual(store.read(state/'manifest.json')['packages'][0]['status'],'waiting_ai')
            result(member); report(state,action)
            self.assertEqual(next_work(state,caps)['next_action'],'import_results')
            self.assertEqual(invoke('import-results','--state',state)['imported'],[member['package_id']])

    def test_group_agent_route_and_followup_keep_declared_role_over_session_preference(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); state,_=setup(root, [('s','a',i*20,11) for i in range(2)])
            m=store.read(state/'manifest.json')
            m['config']['model_roles']={'vision':'vlog-daily-index:vlog-vision'}
            store.dump(state/'manifest.json',m)
            caps=claude_agent(root); snap=store.read(caps)
            snap['preferred_model']='unadvertised-session-default'; store.dump(caps,snap)
            first=next_work(state,caps)
            contract=first['native_contract']
            self.assertEqual((contract['route'],contract['selection_reason']),('agent','declared_vision_role'))
            self.assertEqual(contract['native_spawn_parameters'],{'subagent_type':'vlog-daily-index:vlog-vision'})
            self.assertIsNone(contract['requested_reasoning_effort'])
            bind(state,first); finish(state,caps,first)
            second=next_work(state,caps)
            self.assertEqual(second['next_action'],'followup')
            self.assertEqual(second['native_contract'],contract)

    def test_group_declared_luna_outweighs_preference_and_unavailable_role_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); state,caps=setup(root,[('s','a',0,11)])
            m=store.read(state/'manifest.json'); m['config']['model_roles']={'vision':'Luna'}
            store.dump(state/'manifest.json',m)
            snap=store.read(caps); snap['preferred_model']='not-the-run-role'; store.dump(caps,snap)
            first=next_work(state,caps)
            self.assertEqual(first['native_contract']['selection_reason'],'declared_vision_role')
            self.assertEqual(first['native_contract']['requested_model'],'gpt-6-luna')
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td),[('s','a',0,11)])
            m=store.read(state/'manifest.json'); m['config']['model_roles']={'vision':'missing:vision'}
            store.dump(state/'manifest.json',m)
            with self.assertRaises(ValueError): next_work(state,caps)
            self.assertFalse((state/'vision-dispatch/claims.json').exists())

    def test_same_model_role_tool_or_native_parameter_change_requires_new_worker(self):
        for change in ('role','tool','native_parameters'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as td:
                root=Path(td); state,caps=setup(root,[('s','a',i*20,11) for i in range(2)])
                m=store.read(state/'manifest.json'); m['config']['model_roles']={'vision':'Luna'}
                store.dump(state/'manifest.json',m)
                first=next_work(state,caps,'--model','gpt-6-luna'); bind(state,first); finish(state,caps,first)
                if change=='role':
                    m=store.read(state/'manifest.json'); m['config']['model_roles']['vision']='different:declared-role'
                    store.dump(state/'manifest.json',m)
                else:
                    snap=store.read(caps)
                    if change=='tool': snap['source']['tool']='another.native_tool'
                    else: snap['parameters'].pop('fork_turns')
                    store.dump(caps,snap)
                action=next_work(state,caps,'--model','gpt-6-luna')
                self.assertEqual((action['next_action'],action['reason']),('retire_worker','native_route_or_session_changed'))

    def test_soft_target_preserves_original_11_images_and_packages(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); state, caps = setup(root, [('s','a',0,11), ('s','a',20,3)])
            before = {p: p.read_bytes() for p in root.glob('*.package.json')}
            action = next_work(state, caps)
            self.assertEqual(action['next_action'], 'spawn')
            self.assertEqual(action['presented_images'], 11)
            self.assertEqual(len(action['members']), 1)
            self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_accumulates_whole_short_packages_counts_boundary_presentations(self):
        with tempfile.TemporaryDirectory() as td:
            state, caps = setup(Path(td), [('s','a',i*10,3) for i in range(5)])
            action = next_work(state, caps)
            self.assertEqual(action['presented_images'], 9)
            self.assertEqual(len(action['members']), 3)
            self.assertEqual(len(store.read(state/'vision-dispatch/claims.json')), 3)

    def test_small_ready_group_does_not_wait_to_fill(self):
        with tempfile.TemporaryDirectory() as td:
            state, caps = setup(Path(td), [('s','a',0,3)])
            self.assertEqual(next_work(state,caps)['presented_images'], 3)

    def test_source_time_order_then_directory_no_cross_directory(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',20,3),('t','b',0,3),('s','a',0,3),('u','a',0,3)])
            action=next_work(state,caps)
            self.assertEqual([p['package_id'] for p in action['members']], ['p002','p000','p003'])
            self.assertEqual(len({p['archive_directory'] for p in action['members']}),1)

    def test_pending_bind_is_recovered_not_respawned_even_after_arbitrary_wait(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,11)])
            first=next_work(state,caps)
            for _ in range(3):
                recovered=next_work(state,caps)
                self.assertEqual(recovered['next_action'],'recover_bind')
                self.assertEqual(recovered['group_id'], first['group_id'])
            bind(state,first)
            self.assertEqual(next_work(state,caps)['next_action'],'wait')

    def test_two_groups_then_retirement_and_new_native_identity(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(3)])
            first=next_work(state,caps); bind(state,first); finish(state,caps,first)
            second=next_work(state,caps,free=0)
            self.assertEqual(second['next_action'],'followup')
            self.assertEqual(second['native_agent_id'],'native-1')
            finish(state,caps,second)
            retired=next_work(state,caps)
            self.assertEqual(retired['next_action'],'retire_worker')
            self.assertEqual(retired['reason'],'two_groups_completed')
            next_work(state,None,'--retire-confirmed', retired['worker_id'],'--reason','Native turn ended and worker closed')
            third=next_work(state,caps)
            self.assertEqual(third['next_action'],'spawn')
            with self.assertRaises(ValueError): bind(state,third,'native-1')
            bind(state,third,'native-2')

    def test_directory_change_retires_before_second_group(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,3),('t','b',0,3)])
            first=next_work(state,caps); bind(state,first); finish(state,caps,first)
            action=next_work(state,caps)
            self.assertEqual((action['next_action'],action['reason']),('retire_worker','archive_directory_changed'))

    def test_actual_slots_reserve_and_group_counts_not_member_counts(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*10,3) for i in range(12)])
            self.assertEqual(next_work(state,caps,free=1)['next_action'],'wait')
            first=next_work(state,caps,free=2); bind(state,first)
            second=next_work(state,caps,free=2)
            self.assertEqual(second['next_action'],'spawn')
            self.assertEqual(len(second['members']),3)
            self.assertTrue({p['package_id'] for p in first['members']}.isdisjoint({p['package_id'] for p in second['members']}))

    def test_live_legacy_claim_is_respected_and_caps_group_workers(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(3)])
            m=store.read(state/'manifest.json'); m['config']['vision_concurrency']=1; store.dump(state/'manifest.json',m)
            store.dump(state/'vision-dispatch/claims.json', {'p000':{'worker':'legacy','package_id':'p000'}})
            action=next_work(state,caps)
            self.assertEqual(action['next_action'],'wait')
            self.assertEqual(action['legacy_claims'],['p000'])
            result({'package_path':str(Path(td)/'p000.package.json'),'result_path':str(Path(td)/'p000.result.json')})
            drained=next_work(state,caps,'--drain')
            self.assertEqual((drained['next_action'],drained['legacy_claims']),('wait',['p000']))
            self.assertIn('confirm actual native completion',drained['note'])
            self.assertFalse(invoke('import-results','--state',state)['errors'])
            self.assertEqual(next_work(state,caps,'--drain')['next_action'],'wait')
            invoke('vision-queue','--state',state,'--available-workers',8,'--release','p000')
            self.assertEqual(next_work(state,caps,'--drain')['next_action'],'drain_complete')

    def test_legacy_queue_cannot_release_or_alias_group_worker(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(3)])
            action=next_work(state,caps); bind(state,action)
            with self.assertRaises(ValueError): invoke('vision-queue','--state',state,'--available-workers',8,'--release','p000')
            with self.assertRaises(ValueError): invoke('vision-queue','--state',state,'--available-workers',8,'--claim-worker','native-1','--native-capabilities',caps)

    def test_partial_success_imports_once_only_missing_member_can_be_reassigned(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*10,3) for i in range(4)])
            action=next_work(state,caps); bind(state,action)
            result(action['members'][0]); report(state,action,'failed')
            self.assertEqual(next_work(state,caps)['next_action'],'import_results')
            invoke('import-results','--state',state)
            retired=next_work(state,caps)
            self.assertEqual(retired['next_action'],'retire_worker')
            next_work(state,None,'--retire-confirmed',retired['worker_id'],'--reason','Native failure confirmed')
            retry=next_work(state,caps)
            self.assertEqual({p['package_id'] for p in retry['members']},{'p001','p002','p003'})

    def test_invalid_result_keeps_old_full_frame_validator_and_requires_root(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,3)])
            action=next_work(state,caps); bind(state,action); result(action['members'][0],False)
            report(state,action,'failed')
            imported=invoke('import-results','--state',state)
            self.assertIn('Every supplied image', imported['errors'][0]['error'])
            bad_path=Path(action['members'][0]['result_path']); before=bad_path.read_bytes()
            with self.assertRaises(ValueError): invoke('retry-visual','--state',state,'--package-id','p000','--reason','Correction evidence')
            self.assertEqual(before,bad_path.read_bytes())
            retired=next_work(state,caps)
            next_work(state,None,'--retire-confirmed',retired['worker_id'],'--reason','Stopped')
            self.assertEqual(next_work(state,caps)['next_action'],'root_correction')

    def test_success_cache_and_manifest_and_source_bytes_never_modified_by_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); state,caps=setup(root,[('s','a',0,11),('s','a',20,3)])
            m=store.read(state/'manifest.json'); m['packages'][0]['status']='success'; store.dump(state/'manifest.json',m)
            before=(state/'manifest.json').read_bytes(); raw=(root/'source.bin').read_bytes()
            action=next_work(state,caps)
            self.assertEqual([p['package_id'] for p in action['members']],['p001'])
            self.assertEqual(before,(state/'manifest.json').read_bytes()); self.assertEqual(raw,(root/'source.bin').read_bytes())

    def test_journal_recovery_is_atomic_idempotent_and_legacy_queue_observes_owner(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,11)])
            original=vision_work.recover
            with patch.object(vision_work,'recover',side_effect=[None,RuntimeError('simulated process crash')]):
                with self.assertRaises(RuntimeError): next_work(state,caps)
            self.assertTrue((state/'vision-dispatch/transaction.json').exists())
            q=invoke('vision-queue','--state',state,'--available-workers',8)
            self.assertEqual(q['unassigned_count'],0)
            self.assertEqual(next_work(state,caps)['next_action'],'recover_bind')
            self.assertFalse((state/'vision-dispatch/transaction.json').exists())

    def test_spawn_failure_requires_evidence_and_cannot_release_bound_running_worker(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,11)])
            action=next_work(state,caps)
            with self.assertRaises(ValueError): next_work(state,None,'--group-id',action['group_id'],'--spawn-failed')
            bind(state,action)
            with self.assertRaises(ValueError): next_work(state,None,'--group-id',action['group_id'],'--spawn-failed','--reason','Timeout is not proof')

    def test_current_native_contract_is_preserved_and_route_switch_retires(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(2)])
            first=next_work(state,caps); bind(state,first)
            self.assertEqual(first['native_contract']['native_spawn_parameters'],{'model':'gpt-6-luna','reasoning_effort':'medium','fork_turns':'none'})
            finish(state,caps,first)
            snapshot=store.read(caps); snapshot['source']['session_id']='different-session'; store.dump(caps,snapshot)
            self.assertEqual(next_work(state,caps)['reason'],'native_route_or_session_changed')

    def test_owned_package_change_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,11)])
            action=next_work(state,caps); member=action['members'][0]
            p=store.read(member['package_path']); p['frames'][0]['time']+=1; store.dump(member['package_path'],p)
            blocked=next_work(state,caps)
            self.assertEqual(blocked['next_action'],'root_package_recovery')
            self.assertEqual(blocked['package_errors'][0]['package_id'],member['package_id'])
            self.assertEqual(blocked['package_errors'][0]['expected_digest'],member['package_digest'])
            self.assertIn(member['package_id'],store.read(state/'vision-dispatch/claims.json'))

    def test_dispatch_lock_prevents_competing_owner(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,11)])
            with store.RunLock(state/'vision-dispatch'):
                with self.assertRaises(RuntimeError): next_work(state,caps)
            self.assertEqual(next_work(state,caps)['next_action'],'spawn')

    def test_context_warning_rotates_after_success_without_repeating_cache(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,3)])
            action=next_work(state,caps); bind(state,action); result(action['members'][0]); report(state,action,'context_warning')
            invoke('import-results','--state',state)
            retired=next_work(state,caps)
            self.assertEqual(retired['reason'],'group_failure_or_warning')
            next_work(state,None,'--retire-confirmed',retired['worker_id'],'--reason','Native finished')
            self.assertEqual(next_work(state,caps)['next_action'],'visual_complete')

    def test_receipts_idempotent_do_not_dispatch_new_work(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,3)])
            action=next_work(state,caps)
            self.assertEqual(bind(state,action),bind(state,action))
            result(action['members'][0]); self.assertEqual(report(state,action),report(state,action))

    def test_success_files_and_import_without_native_completion_never_continue(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(2)])
            m=store.read(state/'manifest.json'); m['config']['vision_concurrency']=1; store.dump(state/'manifest.json',m)
            action=next_work(state,caps); bind(state,action); result(action['members'][0])
            invoke('import-results','--state',state)
            waiting=next_work(state,caps)
            self.assertEqual(waiting['next_action'],'wait')
            self.assertEqual(waiting['running_native_agent_ids'],['native-1'])
            q=invoke('vision-queue','--state',state,'--available-workers',8)
            self.assertEqual(q['recommended_vision_workers'],0)

    def test_final_import_without_native_completion_never_marks_visual_complete(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',0,3)])
            action=next_work(state,caps); bind(state,action); result(action['members'][0])
            invoke('import-results','--state',state)
            self.assertEqual(next_work(state,caps)['next_action'],'wait')
            with self.assertRaisesRegex(ValueError,'Native visual turns'):
                invoke('daily-package','--state',state)
            with self.assertRaisesRegex(ValueError,'Native visual turns'):
                invoke('render','--state',state)
            with self.assertRaisesRegex(ValueError,'Native visual turns'):
                invoke('publish','--state',state)
            report(state,action)
            self.assertEqual(next_work(state,caps)['next_action'],'import_results')
            invoke('import-results','--state',state)
            retired=next_work(state,caps)
            self.assertEqual(retired['reason'],'visual_queue_drained')
            next_work(state,None,'--retire-confirmed',retired['worker_id'],'--reason','Native completion verified')
            self.assertEqual(next_work(state,caps)['next_action'],'visual_complete')

    def test_idle_group_worker_still_consumes_legacy_concurrency_limit(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(2)])
            m=store.read(state/'manifest.json'); m['config']['vision_concurrency']=1; store.dump(state/'manifest.json',m)
            action=next_work(state,caps); bind(state,action); finish(state,caps,action)
            # Reconciliation happens in a receipt-only call, leaving an idle worker.
            report(state,action)
            self.assertEqual(invoke('vision-queue','--state',state,'--available-workers',8)['recommended_vision_workers'],0)

    def test_followup_before_native_send_recovers_exact_reserved_task_without_redispatch(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td),[('s','a',i*20,11) for i in range(3)])
            first=next_work(state,caps); bind(state,first); finish(state,caps,first)
            offered=next_work(state,caps)
            self.assertEqual(offered['next_action'],'followup')
            for _ in range(3):
                recovered=next_work(state,caps)
                self.assertEqual(recovered['next_action'],'recover_followup')
                for key in ('group_id','worker_id','native_agent_id','task_path','members','native_contract'):
                    self.assertEqual(recovered[key],offered[key])
            ledger=store.read(state/'vision-dispatch/groups.json')
            self.assertEqual(len(ledger['groups']),2)
            self.assertEqual(ledger['workers'][offered['worker_id']]['status'],'pending_followup')
            report(state,first)  # A previous group's done is not this group's done.
            ledger=store.read(state/'vision-dispatch/groups.json')
            self.assertFalse(ledger['groups'][offered['group_id']]['turn_finished'])
            self.assertEqual(ledger['workers'][offered['worker_id']]['status'],'pending_followup')
            with self.assertRaisesRegex(ValueError,'actual native dispatch evidence'):
                next_work(state,None,'--group-id',offered['group_id'],'--followup-confirmed')

    def test_followup_sent_but_receipt_response_lost_is_idempotently_acknowledged(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td),[('s','a',i*20,11) for i in range(2)])
            first=next_work(state,caps); bind(state,first); finish(state,caps,first)
            offered=next_work(state,caps)
            ack=('--group-id',offered['group_id'],'--followup-confirmed','--reason','Synthetic native tool accepted this exact group')
            # The native tool accepted the task; losing its local ack response does
            # not produce a second followup or a new owner on retry.
            self.assertEqual(next_work(state,None,*ack),next_work(state,None,*ack))
            waiting=next_work(state,caps)
            self.assertEqual(waiting['next_action'],'wait')
            self.assertEqual(waiting['active_groups'][0]['group_id'],offered['group_id'])
            self.assertEqual(waiting['active_groups'][0]['task_path'],offered['task_path'])
            self.assertFalse(store.read(state/'vision-dispatch/groups.json')['groups'][offered['group_id']]['turn_finished'])

    def test_actual_followup_completion_can_close_a_lost_dispatch_ack(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td),[('s','a',i*20,11) for i in range(2)])
            first=next_work(state,caps); bind(state,first); finish(state,caps,first)
            offered=next_work(state,caps)
            with self.assertRaisesRegex(ValueError,'matching-group native completion evidence'):
                next_work(state,None,'--group-id',offered['group_id'],'--outcome','complete')
            finish(state,caps,offered)
            self.assertEqual(next_work(state,caps)['reason'],'two_groups_completed')

    def test_bad_group_cannot_rollback_other_or_own_native_receipts_and_restores_normally(self):
        for damage in ('changed','missing_file','invalid_json','unreadable','missing_manifest'):
            with self.subTest(damage=damage),tempfile.TemporaryDirectory() as td:
                state,caps=setup(Path(td),[('s','a',i*20,11) for i in range(2)])
                a=next_work(state,caps); bind(state,a,'native-A')
                b=next_work(state,caps); bind(state,b,'native-B')
                member=a['members'][0]; path=Path(member['package_path']); original=path.read_bytes()
                m=store.read(state/'manifest.json'); original_record=dict(m['packages'][0])
                if damage=='changed':
                    payload=store.read(path); payload['frames'][0]['time']+=1; store.dump(path,payload)
                elif damage=='missing_file': path.unlink()
                elif damage=='invalid_json': path.write_text('{not json',encoding='utf-8')
                elif damage=='unreadable': path.unlink(); path.mkdir()
                else:
                    m['packages']=[p for p in m['packages'] if p['id']!=member['package_id']]
                    store.dump(state/'manifest.json',m)
                result(b['members'][0]); report(state,b)
                ledger=store.read(state/'vision-dispatch/groups.json')
                self.assertTrue(ledger['groups'][b['group_id']]['turn_finished'])
                blocked=next_work(state,caps)
                self.assertEqual(blocked['next_action'],'root_package_recovery')
                self.assertFalse(blocked['native_turn_finished'])
                self.assertEqual(blocked['native_agent_id'],'native-A')
                self.assertEqual(blocked['package_errors'][0]['original_manifest_record'],original_record)
                self.assertIn(member['package_id'],store.read(state/'vision-dispatch/claims.json'))
                # A's actual native completion is durable even while A is broken.
                self.assertEqual(report(state,a,'failed'),report(state,a,'failed'))
                self.assertTrue(store.read(state/'vision-dispatch/groups.json')['groups'][a['group_id']]['turn_finished'])
                for _ in range(2):
                    still=next_work(state,caps)
                    self.assertEqual(still['next_action'],'root_package_recovery')
                    self.assertTrue(still['native_turn_finished'])
                with self.assertRaisesRegex(ValueError,'Original visual package recovery'):
                    invoke('daily-package','--state',state)
                self.assertIn(member['package_id'],store.read(state/'vision-dispatch/claims.json'))
                if path.is_dir(): path.rmdir()
                path.write_bytes(original)
                if damage=='missing_manifest':
                    m=store.read(state/'manifest.json'); m['packages'].insert(0,original_record)
                    store.dump(state/'manifest.json',m)
                # The original result validator is still required after repair.
                result(member)
                self.assertEqual(next_work(state,caps)['next_action'],'import_results')
                self.assertEqual(invoke('import-results','--state',state)['errors'],[])
                for _ in range(3):
                    action=next_work(state,caps)
                    if action['next_action']=='visual_complete': break
                    self.assertEqual(action['next_action'],'retire_worker')
                    next_work(state,None,'--retire-confirmed',action['worker_id'],'--reason','Synthetic native completion already confirmed')
                self.assertEqual(action['next_action'],'visual_complete')
                self.assertTrue(all(p['status']=='success' for p in store.read(state/'manifest.json')['packages']))

    def test_direct_downstream_rechecks_current_originals_without_prior_next_and_recovers(self):
        for damage in ('changed','missing_file','invalid_json','missing_manifest','same_content_new_path','source_identity_missing'):
            with self.subTest(damage=damage),tempfile.TemporaryDirectory() as td:
                state,caps=setup(Path(td),[('s','a',0,11)])
                action=next_work(state,caps); bind(state,action); member=action['members'][0]
                path=Path(member['package_path']); original=path.read_bytes(); payload=store.read(path)
                m=store.read(state/'manifest.json'); m['config']['timezone']='Asia/Shanghai'
                m['sources'][0].update(status='ready',relative_path='a/s.mp4',duration=99999,
                    metadata={},blocks=[],sample_times=[f['time'] for f in payload['frames']])
                m['frames']=payload['frames']; m['transcription']={'s':{'status':'no_audio'}}
                store.dump(state/'manifest.json',m)
                result(member); self.assertEqual(invoke('import-results','--state',state)['errors'],[])
                m=store.read(state/'manifest.json'); record=dict(m['packages'][0])
                if damage=='changed':
                    changed=dict(payload); changed['extra_damage']=True; store.dump(path,changed)
                elif damage=='missing_file': path.unlink()
                elif damage=='invalid_json': path.write_text('{not json',encoding='utf-8')
                elif damage=='missing_manifest': m['packages']=[]
                elif damage=='source_identity_missing': m['packages'][0].pop('source_id')
                else:
                    alias=path.with_name('same-content-copy.package.json'); alias.write_bytes(original)
                    m['packages'][0]['path']=str(alias)
                store.dump(state/'manifest.json',m)
                report(state,action)  # No next/reconciliation before downstream.
                with self.assertRaisesRegex(ValueError,'Original visual package recovery'):
                    invoke('daily-package','--state',state)
                blocked=next_work(state,caps)
                self.assertEqual(blocked['next_action'],'root_package_recovery')
                self.assertIn(member['package_id'],store.read(state/'vision-dispatch/claims.json'))
                path.write_bytes(original)
                m=store.read(state/'manifest.json'); m['packages']=[record]; store.dump(state/'manifest.json',m)
                # Fresh readonly verification also recognizes restored originals;
                # it does not require a next call to clear stale cached errors.
                daily=invoke('daily-package','--state',state)
                self.assertEqual(daily['validated_packages'],1)
                self.assertTrue(Path(daily['path']).exists())


class DrainWork(unittest.TestCase):
    def test_drain_recovers_and_waits_without_claiming_then_retires(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(2)])
            first=next_work(state,caps)
            self.assertEqual(next_work(state,caps,'--drain')['next_action'],'recover_bind')
            bind(state,first)
            result(first['members'][0])
            self.assertEqual(next_work(state,caps,'--drain')['next_action'],'wait')
            report(state,first)
            self.assertEqual(next_work(state,caps,'--drain')['next_action'],'import_results')
            self.assertFalse(invoke('import-results','--state',state)['errors'])
            retirement=next_work(state,caps,'--drain')
            self.assertEqual(retirement['next_action'],'retire_worker')
            next_work(state,None,'--retire-confirmed',retirement['worker_id'],'--reason','Synthetic native completion')
            self.assertEqual(next_work(state,caps,'--drain')['next_action'],'drain_complete')
            self.assertEqual(len(store.read(state/'vision-dispatch/groups.json')['groups']),1)
            self.assertEqual(next_work(state,caps)['next_action'],'spawn')

    def test_drain_pending_followup_must_recover(self):
        with tempfile.TemporaryDirectory() as td:
            state,caps=setup(Path(td), [('s','a',i*20,11) for i in range(2)])
            first=next_work(state,caps);bind(state,first);finish(state,caps,first)
            follow=next_work(state,caps)
            self.assertEqual(follow['next_action'],'followup')
            self.assertEqual(next_work(state,caps,'--drain')['next_action'],'recover_followup')


if __name__=='__main__': unittest.main()
