"""Prepare, back up, publish, verify or roll back one partial concept partition."""
from pathlib import Path
import argparse,json
from sqlalchemy import text
from kpl_concept_cons_publication import engine_for_database,atomic_write_json,sha256
import kpl_concept_partition_workflow as flow

def connect_context(conn,database,read_only):
    flow.context(conn,read_only=read_only)
    conn.execute(text('SET LOCAL search_path=public,pg_temp'))
    if conn.execute(text('SELECT current_database()')).scalar_one()!=database:raise ValueError('wrong target database')
    state=flow.snapshot(conn,'20000101')
    if any(r['namespace']!='public' for r in state['relations'].values()):raise ValueError('CLI requires public target relations')

def confirmation(action,plan,args):
    if not args.apply:return
    if args.confirm_target!=plan['target_database']:raise ValueError('exact --confirm-target required')
    if action=='publish' and (args.confirm_date!=plan['start_date'] or args.confirm_rows!=plan['raw_rows']):
        raise ValueError('exact --confirm-date and --confirm-rows required')
    if action=='rollback' and args.confirm_run_id!=plan['publication_run_id']:raise ValueError('exact --confirm-run-id required')

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    a=sub.add_parser('prepare');a.add_argument('--database',required=True);a.add_argument('--date',required=True)
    a.add_argument('--review-root',type=Path,required=True);a.add_argument('--output',type=Path,required=True)
    a=sub.add_parser('backup');a.add_argument('--plan',type=Path,required=True);a.add_argument('--output',type=Path,required=True)
    a=sub.add_parser('publish');a.add_argument('--plan',type=Path,required=True);a.add_argument('--backup',type=Path,required=True)
    a.add_argument('--receipt',type=Path,required=True);a.add_argument('--apply',action='store_true')
    a.add_argument('--confirm-target');a.add_argument('--confirm-date');a.add_argument('--confirm-rows',type=int)
    a=sub.add_parser('verify');a.add_argument('--receipt',type=Path,required=True)
    a.add_argument('--recover-receipt',action='store_true');a.add_argument('--rollback-receipt',type=Path)
    a=sub.add_parser('rollback');a.add_argument('--receipt',type=Path,required=True)
    a.add_argument('--rollback-receipt',type=Path,required=True);a.add_argument('--apply',action='store_true')
    a.add_argument('--confirm-target');a.add_argument('--confirm-run-id')
    args=p.parse_args();action=args.action
    if action=='prepare':database=args.database;plan=None
    else:
        original=json.loads(args.receipt.read_text()) if action in ['verify','rollback'] else None
        plan_path=Path(original['plan_file']) if original else args.plan
        plan=flow.read_plan(plan_path,for_write=action in ['publish','rollback'])
        database=plan['target_database']
        if original and (original['plan_sha256']!=sha256(plan_path)
            or original['backup_manifest_sha256']!=sha256(Path(original['backup_manifest']))):
            raise ValueError('receipt does not bind the current plan/backup')
        if action in ['publish','rollback']:confirmation(action,plan,args)
    receipt_file=args.rollback_receipt if action=='rollback' else args.receipt if action=='publish' else None
    if receipt_file and receipt_file.exists():raise ValueError('new receipt path required')
    engine=engine_for_database(database)
    try:
        with engine.connect() as conn:
            tx=conn.begin()
            try:
                connect_context(conn,database,action in ['prepare','backup','verify'])
                if action=='prepare':
                    result=flow.prepare(conn,database=database,day=args.date,
                        review_root=args.review_root,output=args.output)
                elif action=='backup':
                    result=flow.backup(conn,args.plan,args.output)
                elif action=='publish':
                    result=flow.publish(conn,args.plan,args.backup)
                elif action=='rollback':
                    result=flow.rollback(conn,plan_path,Path(original['backup_manifest']),original)
                    result.update(publication_receipt=str(args.receipt.resolve()),
                        publication_receipt_sha256=sha256(args.receipt),plan_file=str(plan_path.resolve()),
                        plan_sha256=sha256(plan_path),backup_manifest=original['backup_manifest'],
                        backup_manifest_sha256=original['backup_manifest_sha256'])
                else:
                    if args.rollback_receipt:
                        restored=json.loads(args.rollback_receipt.read_text())
                        if (restored.get('mode')!='kpl_concept_partial_partition_rollback_receipt'
                            or restored.get('status') not in ['rolled_back','commit_prepared']
                            or restored.get('publication_receipt_sha256')!=sha256(args.receipt)):
                            raise ValueError('invalid rollback receipt')
                        before=flow.read_backup(Path(original['backup_manifest']),plan_path,plan)
                        flow.assert_snapshot(flow.snapshot(conn,plan['start_date']),before)
                        if restored['restored_snapshot_sha256']!=flow.fingerprint(before):raise ValueError('restore fingerprint differs')
                        result=dict(status='restored_snapshot_verified',raw_rows=len(before['raw']))
                    else:
                        state=flow.verify_published(conn,plan,original)
                        result=dict(status='published_snapshot_verified',raw_rows=len(state['raw']))
                if action in ['publish','rollback']:
                    if args.apply:
                        atomic_write_json(receipt_file,result)
                        tx.commit()
                        result.update(status='published' if action=='publish' else 'rolled_back',transaction_committed=True)
                    else:
                        tx.rollback();result.update(status='dry_run_rolled_back',transaction_committed=False)
                    atomic_write_json(receipt_file,result)
                else:tx.rollback()
            except Exception:
                if tx.is_active:tx.rollback()
                raise
    finally:engine.dispose()
    if action=='verify' and args.recover_receipt:
        if args.rollback_receipt:
            restored.update(status='rolled_back',transaction_committed=True)
            atomic_write_json(args.rollback_receipt,restored)
        else:
            original.update(status='published',transaction_committed=True)
            atomic_write_json(args.receipt,original)
    print(json.dumps(dict(action=action,status=result.get('status','complete'),
        publication_ready=result.get('publication_ready'),database=database),ensure_ascii=False))
if __name__=='__main__':main()
